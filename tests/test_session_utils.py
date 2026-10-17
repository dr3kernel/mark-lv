import asyncio
import time
import pytest

from core.session_utils import supervised, classify_live_error


# ── classify_live_error tests ─────────────────────────────────────────────────

def test_classify_live_error_bad_key_precedence():
    """Verify 'bad_key' is evaluated BEFORE INVALID_ARGUMENT."""
    err = "API key not valid. Please pass a valid API key. INVALID_ARGUMENT: Bad credentials"
    assert classify_live_error(err) == "bad_key"

    err_1007 = "WebSocket closed with code 1007 (INVALID_ARGUMENT)"
    assert classify_live_error(err_1007) == "bad_key"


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
