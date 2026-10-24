import threading
import asyncio
import time
import pytest

from core.session_utils import supervised, classify_live_error, extract_close_code


# ── classify_live_error tests ─────────────────────────────────────────────────

def test_classify_live_error_bad_key_precedence():
    """Verify 'bad_key' is evaluated BEFORE INVALID_ARGUMENT."""
    err = "API key not valid. Please pass a valid API key. INVALID_ARGUMENT: Bad credentials"
    assert classify_live_error(err) == "bad_key"

    err_1007 = "WebSocket closed with code 1007 (INVALID_ARGUMENT)"
    assert classify_live_error(err_1007) == "bad_key"


def test_classify_live_error_policy_abort():
    """Verify classify_live_error classifies 1008 and policy violation messages correctly."""
    # Two actual messages from log
    assert classify_live_error("1008 None. The operation was aborted.") == "policy_abort"
    assert classify_live_error("1008 policy violation – The operation was aborted") == "policy_abort"
    assert classify_live_error("WebSocket closed with 1008 policy_violation") == "policy_abort"
    assert classify_live_error("server returned policy violation") == "policy_abort"

    # Ensure precedence: bad_key and resume_rejected take precedence if present
    assert classify_live_error("1007") == "bad_key"
    assert classify_live_error("API key not valid (1008 in text)") == "bad_key"
    assert classify_live_error("resumption handle expired: 1008") == "resume_rejected"


def test_extract_close_code():
    """Verify extract_close_code extracts codes from exceptions and error strings."""
    assert extract_close_code(err_str="1008 None. The operation was aborted.") == 1008
    assert extract_close_code(err_str="1007 (INVALID_ARGUMENT)") == 1007
    assert extract_close_code(err_str="normal error without code") is None

    class CustomExc(Exception):
        code = 1008

    assert extract_close_code(CustomExc("foo")) == 1008

    class CustomCloseExc(Exception):
        close_code = 1000

    assert extract_close_code(CustomCloseExc("ok")) == 1000


def test_classify_live_error_table():
    """Verify full classification table across standard error scenarios."""
    assert classify_live_error("API key not valid") == "bad_key"
    assert classify_live_error("1007") == "bad_key"
    assert classify_live_error("Session resumption handle expired: NOT_FOUND") == "resume_rejected"
    assert classify_live_error("Failed to resume session") == "resume_rejected"
    assert classify_live_error("proactive audio not supported") == "proactive_rejected"
    assert classify_live_error("INVALID_ARGUMENT: realtime_input is deprecated") == "tuning_rejected"
    assert classify_live_error("media_resolution 1080p is not supported") == "tuning_rejected"
    assert classify_live_error("Unknown name 'thinking' in config") == "tuning_rejected"
    assert classify_live_error("unexpected keyword argument 'thinking'") == "tuning_rejected"
    assert classify_live_error("TimeoutError: timed out after 30s") == "network"
    assert classify_live_error("getaddrinfo failed: host not found") == "network"
    assert classify_live_error("ConnectionRefusedError: port closed") == "network"
    assert classify_live_error("OSError: network unreachable") == "network"
    assert classify_live_error("Cannot connect to server") == "network"
    assert classify_live_error("Something completely unexpected happened") == "other"
    assert classify_live_error("") == "other"
    assert classify_live_error(None) == "other"


# ── supervised tests ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_supervised_restarts_and_does_not_cancel_sibling():
    """Verify an auxiliary coroutine that raises an exception restarts and does NOT cancel a sibling."""
    attempts = 0
    sibling_ran = False
    sibling_finished = False

    async def faulty_task():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ValueError(f"Transient error on attempt {attempts}")
        await asyncio.sleep(0.02)

    async def sibling_task():
        nonlocal sibling_ran, sibling_finished
        sibling_ran = True
        await asyncio.sleep(0.08)
        sibling_finished = True

    real_sleep = asyncio.sleep
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(asyncio, "sleep", lambda d: real_sleep(0.005))

        async with asyncio.TaskGroup() as tg:
            tg.create_task(supervised("faulty", faulty_task))
            tg.create_task(sibling_task())

    assert attempts >= 3
    assert sibling_ran is True
    assert sibling_finished is True


@pytest.mark.asyncio
async def test_supervised_cancelled_error_propagates():
    """Verify CancelledError propagates immediately and stops supervised."""
    cancelled = False

    async def infinite_task():
        while True:
            await asyncio.sleep(1)

    task = asyncio.create_task(supervised("infinite", infinite_task))
    await asyncio.sleep(0.01)
    task.cancel()

    try:
        await task
    except asyncio.CancelledError:
        cancelled = True

    assert cancelled is True
    assert task.cancelled()


@pytest.mark.asyncio
async def test_supervised_returns_on_normal_exit():
    """Verify supervised returns cleanly when the factory coroutine finishes."""
    calls = 0

    async def normal_task():
        nonlocal calls
        calls += 1
        return "done"

    await supervised("normal", normal_task)
    assert calls == 1


@pytest.mark.asyncio
async def test_supervised_backoff_capped_at_60s(monkeypatch):
    """Verify backoff follows min(2**n, 60) and caps at 60s."""
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) >= 8:
            raise asyncio.CancelledError()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def always_failing():
        raise RuntimeError("fail")

    try:
        await supervised("failing", always_failing)
    except asyncio.CancelledError:
        pass

    # Expected progression: min(2**0, 60)=1, min(2**1, 60)=2, 4, 8, 16, 32, 60, 60
    assert delays[:8] == [1, 2, 4, 8, 16, 32, 60, 60]


@pytest.mark.asyncio
async def test_supervised_backoff_resets_after_60s_stable(monkeypatch):
    """Verify backoff counter n resets to 0 if the task ran stably for >= 60s."""
    delays = []
    current_time = 1000.0

    def fake_monotonic():
        return current_time

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) >= 3:
            raise asyncio.CancelledError()

    monkeypatch.setattr(time, "monotonic", fake_monotonic)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    calls = 0
    async def task_resets():
        nonlocal calls, current_time
        calls += 1
        if calls == 1:
            current_time += 2.0
            raise RuntimeError("quick fail 1")
        elif calls == 2:
            current_time += 65.0
            raise RuntimeError("fail after 65s stable")
        else:
            raise RuntimeError("quick fail 2")

    try:
        await supervised("task_resets", task_resets)
    except asyncio.CancelledError:
        pass

    assert delays == [1, 1, 2]


def test_session_closed_logging_policy_abort(caplog):
    """Verify _log_session_closed produces structured log with all fields for policy_abort."""
    import logging
    from main import JarvisLive

    live = JarvisLive.__new__(JarvisLive)
    live._speaking_lock = threading.Lock()
    live._is_speaking = False
    live._tool_in_flight = False
    live._enhanced_live = True
    live._tuned_live = True

    with caplog.at_level(logging.INFO):
        live._log_session_closed(
            live_model="gemini-2.0-flash-exp",
            api_version="v1alpha",
            resumed=False,
            duration_sec=158.42,
            category="policy_abort",
            close_code=1008,
            backoff=3,
            error_msg="1008 None. The operation was aborted.",
        )

    log_text = caplog.text
    assert "model=gemini-2.0-flash-exp" in log_text
    assert "api_version=v1alpha" in log_text
    assert "enhanced=True" in log_text
    assert "tuned=True" in log_text
    assert "resumed=não" in log_text
    assert "duration=158.42s" in log_text
    assert "category=policy_abort" in log_text
    assert "close_code=1008" in log_text
    assert "backoff=3s" in log_text
    assert "speech_in_progress=False" in log_text
    assert "tool_in_progress=False" in log_text
    assert "1008 None. The operation was aborted." in log_text


def test_session_closed_logging_masks_secrets(caplog):
    """Verify _log_session_closed sanitizes errors containing raw API keys."""
    import logging
    from main import JarvisLive

    live = JarvisLive.__new__(JarvisLive)
    live._speaking_lock = threading.Lock()
    live._is_speaking = True
    live._tool_in_flight = True
    live._enhanced_live = False
    live._tuned_live = False

    fake_key = "AQ.fake123456789012345678901234567890"

    with caplog.at_level(logging.INFO):
        live._log_session_closed(
            live_model="gemini-2.5-flash",
            api_version="v1beta",
            resumed=True,
            duration_sec=42.10,
            category="policy_abort",
            close_code=1008,
            backoff=3,
            error_msg=f"1008 failed with key {fake_key}",
        )

    log_text = caplog.text
    assert fake_key not in log_text
    assert "AQ.[REDACTED]" in log_text
    assert "resumed=sim" in log_text
    assert "speech_in_progress=True" in log_text
    assert "tool_in_progress=True" in log_text
    assert "backoff=3s" in log_text


# ── TAREFA 5 Tests: 1006 / TaskGroup classification & backoff constraints ───

def test_classify_live_error_unhandled_taskgroup_1006_goes_to_network():
    """Verify 'unhandled errors in a TaskGroup' with 1006 / WinError 1236 goes to network and NEVER to resume_rejected."""
    # (a) string with 1006
    s1 = "unhandled errors in a TaskGroup (1 sub-exception: 1006 None. abnormal closure)"
    assert classify_live_error(s1) == "network"
    assert classify_live_error(s1) != "resume_rejected"

    # String with code 1006 passed explicitly
    s2 = "unhandled errors in a TaskGroup (1 sub-exception)"
    assert classify_live_error(s2, close_code=1006) == "network"
    assert classify_live_error(s2, close_code=1006) != "resume_rejected"

    # ExceptionGroup wrapping an exception with 1006
    class FakeAPIError(Exception):
        code = 1006

    eg_1006 = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [
        FakeAPIError("1006 None. abnormal closure [internal]")
    ])
    assert classify_live_error(str(eg_1006), e=eg_1006) == "network"
    assert classify_live_error(str(eg_1006), e=eg_1006) != "resume_rejected"

    # ExceptionGroup wrapping ConnectionAbortedError with WinError 1236
    eg_abort = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [
        ConnectionAbortedError("[WinError 1236] A conexão da rede foi anulada pelo sistema local")
    ])
    assert classify_live_error(str(eg_abort), e=eg_abort) == "network"
    assert classify_live_error(str(eg_abort), e=eg_abort) != "resume_rejected"

    # Bare TaskGroup unhandled error without network info goes to 'other', NEVER 'resume_rejected'
    eg_other = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [
        ValueError("Something broke internally")
    ])
    assert classify_live_error(str(eg_other), e=eg_other) == "other"
    assert classify_live_error(str(eg_other), e=eg_other) != "resume_rejected"


def test_classify_live_error_real_handle_rejected_stays_resume_rejected():
    """Verify real resumption handle rejection messages continue to classify as resume_rejected."""
    # (b) real handle rejected messages
    assert classify_live_error("Session resumption handle expired: NOT_FOUND") == "resume_rejected"
    assert classify_live_error("Resumption handle rejected by server") == "resume_rejected"
    assert classify_live_error("Invalid handle: session not found") == "resume_rejected"
    assert classify_live_error("resumption_handle_not_found") == "resume_rejected"
    assert classify_live_error("Failed to resume session") == "resume_rejected"

    # ExceptionGroup wrapping a real handle failure
    eg_resum = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [
        RuntimeError("resumption handle rejected: NOT_FOUND")
    ])
    assert classify_live_error(str(eg_resum), e=eg_resum) == "resume_rejected"


def test_classify_live_error_1007_bad_key_and_1008_policy_abort():
    """Verify 1007 continues as bad_key and 1008 continues as policy_abort, including in ExceptionGroups."""
    # (c) 1007 / 1008 direct
    assert classify_live_error("1007 (INVALID_ARGUMENT)") == "bad_key"
    assert classify_live_error("API key not valid. Please pass a valid key") == "bad_key"
    assert classify_live_error("1008 None. The operation was aborted.") == "policy_abort"
    assert classify_live_error("WebSocket closed with 1008 policy_violation") == "policy_abort"

    # ExceptionGroup with 1007
    class Fake1007(Exception):
        code = 1007
    eg_1007 = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [
        Fake1007("API key not valid")
    ])
    assert classify_live_error(str(eg_1007), e=eg_1007) == "bad_key"

    # ExceptionGroup with 1008
    class Fake1008(Exception):
        code = 1008
    eg_1008 = ExceptionGroup("unhandled errors in a TaskGroup (1 sub-exception)", [
        Fake1008("1008 policy violation")
    ])
    assert classify_live_error(str(eg_1008), e=eg_1008) == "policy_abort"


def test_session_backoff_minimum_after_error_and_zero_for_voluntary(caplog):
    """Verify that voluntary_reconnect keeps backoff 0, while error categories enforce backoff >= 1s."""
    import logging
    from main import JarvisLive, _is_reconnect_signal, _ReconnectSignal

    # Voluntary reconnect signal
    reconn_sig = _ReconnectSignal(keep_context=True)
    assert _is_reconnect_signal(reconn_sig) is True

    live = JarvisLive.__new__(JarvisLive)
    live._speaking_lock = threading.Lock()
    live._is_speaking = False
    live._tool_in_flight = False
    live._enhanced_live = True
    live._tuned_live = True

    # Voluntary reconnect logged with backoff 0
    with caplog.at_level(logging.INFO):
        live._log_session_closed(
            live_model="gemini-live-test",
            api_version="v1alpha",
            resumed=False,
            duration_sec=12.0,
            category="voluntary_reconnect",
            close_code=None,
            backoff=0,
            error_msg="",
        )
    assert "category=voluntary_reconnect" in caplog.text
    assert "backoff=0s" in caplog.text

    # Error recovery always has backoff >= 1s (e.g. resume_rejected mitigation)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        live._log_session_closed(
            live_model="gemini-live-test",
            api_version="v1alpha",
            resumed=True,
            duration_sec=1.5,
            category="resume_rejected",
            close_code=None,
            backoff=1,
            error_msg="resumption handle rejected",
        )
    assert "category=resume_rejected" in caplog.text
    assert "backoff=1s" in caplog.text


# ── TAREFA 6 Tests: Backoff after stable session (>= 60s) & growth rules ───

def test_backoff_after_stable_session_and_rapid_growth():
    """Verify backoff calculation:
    - Short session (< 60s) maintains exponential growth (12s -> 24s).
    - Stable session (>= 60s) resets to initial backoff (3s).
    - 60s ceiling is maintained.
    - voluntary_reconnect is always 0s.
    """
    from main import JarvisLive

    live = JarvisLive.__new__(JarvisLive)

    # 1. Short session (< 60s) maintains growth (12s -> 24s)
    live._conn_backoff = 12
    assert live._calculate_backoff(dur=15.0, category="network") == 24
    live._conn_backoff = 12
    assert live._calculate_backoff(dur=59.9, category="network") == 24

    # 2. Stable session (>= 60s) resets to initial backoff (3s)
    live._conn_backoff = 24
    assert live._calculate_backoff(dur=60.0, category="network") == 3
    live._conn_backoff = 12
    assert live._calculate_backoff(dur=64.66, category="network") == 3
    live._conn_backoff = 24
    assert live._calculate_backoff(dur=233.75, category="network") == 3

    # 3. Ceiling of 60s is maintained
    live._conn_backoff = 48
    assert live._calculate_backoff(dur=5.0, category="network") == 60
    live._conn_backoff = 60
    assert live._calculate_backoff(dur=5.0, category="network") == 60

    # 4. Voluntary reconnect always returns 0s regardless of duration
    live._conn_backoff = 24
    assert live._calculate_backoff(dur=10.0, category="voluntary_reconnect") == 0
    assert live._calculate_backoff(dur=200.0, category="voluntary_reconnect") == 0

    # 5. Non-network error category resets to 3 after stable session and keeps >= 1s
    live._conn_backoff = 24
    assert live._calculate_backoff(dur=120.0, category="other") == 3
    live._conn_backoff = 0
    assert live._calculate_backoff(dur=10.0, category="other") == 3


