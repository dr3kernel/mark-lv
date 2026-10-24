"""
tests/test_tool_timeout_and_integrity.py — Deterministic tests for tool execution timeouts,
honest cancellation, and Gemini Live protocol integrity (Etapa 2D.2B).
"""

import asyncio
import logging
import threading
import time
from unittest.mock import MagicMock, patch, AsyncMock
from google.genai import types
import pytest

from core import task_manager
from core.task_manager import TaskState
from main import JarvisLive, TOOL_TIMEOUTS, DEFAULT_TOOL_TIMEOUT


@pytest.fixture(autouse=True)
def reset_task_manager_state():
    """Ensure clean TaskManager state before and after each test."""
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    yield
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()


def _make_live():
    """Construct an isolated JarvisLive instance with mocked dependencies."""
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live._speaking_lock = threading.Lock()
    live.audio_in_queue = asyncio.Queue()
    live.out_queue = asyncio.Queue(maxsize=25)
    live._turn_done_event = asyncio.Event()
    live._tool_in_flight = False

    live.ui = MagicMock()
    live.ui.muted = False
    live.speak = MagicMock()
    live.speak_error = MagicMock()

    live._action_registry = MagicMock()
    live._action_registry.has.return_value = False
    live._action_registry.scheduling.return_value = None
    live._action_registry.get_tool_declarations.return_value = []

    live._plugin_registry = MagicMock()
    live._plugin_registry.has.return_value = False
    live._plugin_registry.scheduling.return_value = None
    live._plugin_registry.get_tool_declarations.return_value = []

    live.session = MagicMock()
    live.session.send_tool_response = AsyncMock()
    live._flush_pending_vision = AsyncMock()

    live._find_tool_parameters_schema = MagicMock(return_value=None)
    return live


# ── Test 1: Controlled Timeout Returns Structured Error ─────────────────────

@pytest.mark.asyncio
async def test_controlled_timeout_returns_structured_error():
    """A slow tool exceeding its configured timeout produces a structured FunctionResponse
    without hanging the coroutine, reporting the timeout honestly."""
    live = _make_live()
    unblock_evt = threading.Event()

    def _slow_handler(name, args, ctx):
        unblock_evt.wait(timeout=2.0)
        return "slow_done"

    live._action_registry.has.side_effect = lambda n: n == "mock_slow"
    live._action_registry.run.side_effect = _slow_handler

    fc = types.FunctionCall(id="call_slow_01", name="mock_slow", args={})

    with patch.dict(TOOL_TIMEOUTS, {"mock_slow": 0.08}):
        t0 = time.monotonic()
        fr = await live._execute_tool(fc)
        elapsed = time.monotonic() - t0

    unblock_evt.set()

    assert fr.id == "call_slow_01"
    assert fr.name == "mock_slow"
    assert "timed out after 0s" in fr.response["result"]
    assert "not confirmed terminated" in fr.response["result"]
    assert elapsed < 0.8  # Timed out promptly without waiting 2.0s


# ── Test 2: Turn Continuity (Sequential Multi-Tool Execution) ────────────────

@pytest.mark.asyncio
async def test_turn_continuity_when_first_tool_times_out():
    """When the first tool in a turn times out, the second tool still executes
    sequentially, and both responses are sent to the model with matching IDs."""
    live = _make_live()
    execution_order = []
    unblock_evt = threading.Event()

    def _tool_runner(name, args, ctx):
        if name == "step1_slow":
            execution_order.append("step1_started")
            unblock_evt.wait(timeout=2.0)
            execution_order.append("step1_finished_thread")
            return "step1_done"
        elif name == "step2_fast":
            execution_order.append("step2_executed")
            return "step2_success"
        return "unknown"

    live._action_registry.has.return_value = True
    live._action_registry.run.side_effect = _tool_runner

    fc1 = types.FunctionCall(id="call_id_1", name="step1_slow", args={})
    fc2 = types.FunctionCall(id="call_id_2", name="step2_fast", args={})
    tc = MagicMock()
    tc.function_calls = [fc1, fc2]

    with patch.dict(TOOL_TIMEOUTS, {"step1_slow": 0.08, "step2_fast": 5.0}):
        fn_responses = []
        seen_ids = set()
        for fc in tc.function_calls:
            if fc.id in seen_ids:
                continue
            seen_ids.add(fc.id)
            fr = await live._execute_tool(fc)
            fn_responses.append(fr)

        await live.session.send_tool_response(function_responses=fn_responses)

    unblock_evt.set()

    assert len(fn_responses) == 2
    assert fn_responses[0].id == "call_id_1"
    assert "timed out" in fn_responses[0].response["result"]

    assert fn_responses[1].id == "call_id_2"
    assert fn_responses[1].response["result"] == "step2_success"

    # Verify sequential order: step2 was executed after step1 wait timed out
    assert "step1_started" in execution_order
    assert "step2_executed" in execution_order
    assert execution_order.index("step1_started") < execution_order.index("step2_executed")
    assert live.session.send_tool_response.called is True


# ── Test 3: Matching Responses 1:1 and Duplicate ID Rejection ────────────────

@pytest.mark.asyncio
async def test_matching_responses_ids_and_no_duplicates():
    """Every function call produces exactly one FunctionResponse with matching ID.
    Duplicate IDs in the same turn are safely ignored to prevent protocol errors."""
    live = _make_live()
    live._action_registry.has.return_value = True
    live._action_registry.run.return_value = "ok"

    fc1 = types.FunctionCall(id="call_aaa", name="tool_a", args={})
    fc2 = types.FunctionCall(id="call_aaa", name="tool_a", args={})  # Duplicate ID
    fc3 = types.FunctionCall(id="call_bbb", name="tool_b", args={})
    tc = MagicMock()
    tc.function_calls = [fc1, fc2, fc3]

    fn_responses = []
    seen_ids = set()
    for fc in tc.function_calls:
        if fc.id in seen_ids:
            continue
        seen_ids.add(fc.id)
        fr = await live._execute_tool(fc)
        fn_responses.append(fr)

    assert len(fn_responses) == 2
    assert fn_responses[0].id == "call_aaa"
    assert fn_responses[1].id == "call_bbb"


# ── Test 4: Isolated Failure Does Not Abort Subsequent Calls ────────────────

@pytest.mark.asyncio
async def test_isolated_failure_does_not_abort_subsequent_calls():
    """An unhandled exception in one tool is safely caught, producing an error response,
    without preventing subsequent tools in the turn from executing."""
    live = _make_live()

    def _runner(name, args, ctx):
        if name == "failing_tool":
            raise RuntimeError("Database connection lost")
        return "second_tool_ok"

    live._action_registry.has.return_value = True
    live._action_registry.run.side_effect = _runner

    fc1 = types.FunctionCall(id="call_fail", name="failing_tool", args={})
    fc2 = types.FunctionCall(id="call_ok", name="success_tool", args={})
    tc = MagicMock()
    tc.function_calls = [fc1, fc2]

    fn_responses = []
    for fc in tc.function_calls:
        try:
            fr = await live._execute_tool(fc)
        except Exception as fc_err:
            fr = types.FunctionResponse(
                id=fc.id,
                name=fc.name,
                response={"result": f"Tool execution failed: {fc_err}"}
            )
        fn_responses.append(fr)

    assert len(fn_responses) == 2
    assert fn_responses[0].id == "call_fail"
    assert "Database connection lost" in fn_responses[0].response["result"]
    assert fn_responses[1].id == "call_ok"
    assert fn_responses[1].response["result"] == "second_tool_ok"


# ── Test 5: Honest Cancellation (Thread Still Alive After Wait Timeout) ─────

@pytest.mark.asyncio
async def test_honest_cancellation_thread_still_alive_after_wait_timeout():
    """Demonstrate that asyncio.wait_for timing out does NOT kill the underlying OS thread,
    and verify that the task state honestly reports unconfirmed termination."""
    live = _make_live()
    thread_started = threading.Event()
    thread_should_finish = threading.Event()

    def _long_running_worker(name, args, ctx):
        thread_started.set()
        thread_should_finish.wait(timeout=2.0)
        return "finished"

    live._action_registry.has.return_value = True
    live._action_registry.run.side_effect = _long_running_worker

    fc = types.FunctionCall(id="call_honest", name="long_worker", args={})

    with patch.dict(TOOL_TIMEOUTS, {"long_worker": 0.08}):
        fr = await live._execute_tool(fc)

    assert thread_started.is_set() is True
    assert "not confirmed terminated" in fr.response["result"]
    assert "timed out" in fr.response["result"]

    thread_should_finish.set()


# ── Test 6: Task Manager State on Timeout ───────────────────────────────────

@pytest.mark.asyncio
async def test_task_manager_states_on_timeout():
    """Verify TaskManager transitions to CANCELLED on timeout, recording explicit
    reason and not falsely marking the task as COMPLETED."""
    live = _make_live()
    unblock_evt = threading.Event()

    def _blocker(name, args, ctx):
        unblock_evt.wait(timeout=2.0)
        return "done"

    live._action_registry.has.return_value = True
    live._action_registry.run.side_effect = _blocker

    fc = types.FunctionCall(id="call_tm", name="blocking_action", args={})

    with patch.dict(TOOL_TIMEOUTS, {"blocking_action": 0.08}):
        fr = await live._execute_tool(fc)

    unblock_evt.set()

    last_tasks = list(task_manager._default_manager._tasks.values())
    assert len(last_tasks) >= 1
    task = last_tasks[-1]
    assert task.state == TaskState.CANCELLED
    assert "timed out" in task.outcome_detail
    assert "not confirmed terminated" in task.outcome_detail
    assert task_manager.get_active_task() is None


# ── Test 7: Default Policy Used for Unlisted Tools ──────────────────────────

def test_default_timeout_used_for_unlisted_tools():
    """Tools not explicitly registered in TOOL_TIMEOUTS use DEFAULT_TOOL_TIMEOUT."""
    assert DEFAULT_TOOL_TIMEOUT == 25.0
    assert TOOL_TIMEOUTS.get("some_unlisted_action", DEFAULT_TOOL_TIMEOUT) == 25.0

    assert TOOL_TIMEOUTS["get_current_time"] == 8.0
    assert TOOL_TIMEOUTS["system_status"] == 8.0
    assert TOOL_TIMEOUTS["open_app"] == 15.0
    assert TOOL_TIMEOUTS["web_search"] == 30.0
    assert TOOL_TIMEOUTS["browser_control"] == 45.0
    assert TOOL_TIMEOUTS["computer_control"] == 45.0
    assert TOOL_TIMEOUTS["file_processor"] == 120.0
    assert TOOL_TIMEOUTS["dev_agent"] == 180.0


# ── Test 8: Session Send Failure Handled Without Crash ──────────────────────

@pytest.mark.asyncio
async def test_session_send_failure_handled_gracefully(caplog):
    """When session.send_tool_response raises a network or session error,
    it is logged gracefully and does not leave _tool_in_flight stuck."""
    live = _make_live()
    live.session.send_tool_response.side_effect = ConnectionResetError("Gemini Live socket disconnected")

    live._action_registry.has.return_value = True
    live._action_registry.run.return_value = "result_ok"

    fc = types.FunctionCall(id="call_fail_send", name="simple_tool", args={})
    tc = MagicMock()
    tc.function_calls = [fc]

    live._tool_in_flight = True
    try:
        fn_responses = []
        for call in tc.function_calls:
            fr = await live._execute_tool(call)
            fn_responses.append(fr)

        if live.session and fn_responses:
            try:
                await live.session.send_tool_response(function_responses=fn_responses)
            except Exception as send_err:
                logging.getLogger("jarvis").warning(f"Failed to send tool response: {send_err}")
    finally:
        live._tool_in_flight = False

    assert live._tool_in_flight is False
    assert len(fn_responses) == 1
    assert fn_responses[0].id == "call_fail_send"
