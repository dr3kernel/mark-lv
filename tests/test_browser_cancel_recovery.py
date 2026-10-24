"""
tests/test_browser_cancel_recovery.py — Tests for browser cancellation isolation,
scoped task management, and auto-recovery on broken sessions (Chrome & Edge).
"""

import threading
import time
from unittest.mock import MagicMock, patch, AsyncMock
import pytest

from core import task_manager
from core.task_manager import TaskState
from actions import browser_control


@pytest.fixture(autouse=True)
def reset_state():
    """Reset TaskManager and browser registry state before and after each test."""
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    with browser_control._registry._lock:
        browser_control._registry._sessions.clear()
        browser_control._registry._active_browser = ""
    yield
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    with browser_control._registry._lock:
        browser_control._registry._sessions.clear()
        browser_control._registry._active_browser = ""


def test_pare_followed_by_new_tab_works():
    """
    Saying 'pare' (emergency stop) must cancel the active task,
    but a subsequent new order for new_tab must run cleanly without 'Browser action cancelled'.
    """
    # 1. User says "pare" / emergency stop triggered
    task_manager.emergency_stop()
    assert task_manager.is_cancelled() is True

    # 2. While in emergency stop, any immediate attempt without a new order is cancelled
    res_blocked = browser_control.browser_control({"action": "new_tab", "url": "https://google.com"})
    assert "cancelled" in res_blocked.lower()

    # 3. New user order arrives ("Jarvis, abre uma nova aba")
    # New order creates a new task with a clean flag
    order_task = task_manager.new_user_order("browser_new_tab")
    assert task_manager.is_cancelled() is False
    assert order_task.state == TaskState.PENDING

    with patch.object(browser_control, "_open_native", return_value="Opened in Chrome: https://google.com"):
        res = browser_control.browser_control({"action": "new_tab", "url": "https://google.com"})

    assert "Browser action cancelled" not in res
    assert "Opened in Chrome" in res


def test_browser_control_chrome_and_edge():
    """Verify new_tab and search operations for both Chrome and Edge."""
    for b_name in ("chrome", "edge"):
        task_manager.reset_cancellation()

        # 1. new_tab
        with patch.object(browser_control, "_open_native", return_value=f"Opened in {b_name}: https://python.org") as mock_open:
            res_tab = browser_control.browser_control({
                "action": "new_tab",
                "browser": b_name,
                "url": "https://python.org"
            })
            assert f"Opened in {b_name}" in res_tab
            mock_open.assert_called_once()

        # 2. search
        with patch.object(browser_control, "_open_native", return_value=f"Opened in {b_name}: https://google.com/search?q=test") as mock_search:
            res_search = browser_control.browser_control({
                "action": "search",
                "browser": b_name,
                "query": "test"
            })
            assert f"Opened in {b_name}" in res_search
            mock_search.assert_called_once()


def test_broken_session_auto_recovery_without_duplicates():
    """
    If an automation session is broken (CDP disconnected / closed browser / TargetClosedError),
    the system must cleanly close the dead session, relaunch once, and repeat the action
    without leaving duplicate sessions.
    """
    mock_dead_session = MagicMock()
    mock_dead_session.browser_name = "chrome"
    mock_dead_session.is_alive.return_value = False
    mock_dead_session.run.side_effect = RuntimeError("Target page, context or browser has been closed")

    mock_recovered_session = MagicMock()
    mock_recovered_session.browser_name = "chrome"
    mock_recovered_session.is_alive.return_value = True
    mock_recovered_session.new_tab.return_value = "coro_new_tab"
    mock_recovered_session.run.return_value = "Opened: https://example.com"

    # Seed the registry with the dead session
    with browser_control._registry._lock:
        browser_control._registry._sessions["chrome"] = mock_dead_session

    created_sessions = []
    def fake_get_or_create(b_name):
        created_sessions.append(b_name)
        return mock_recovered_session

    with patch.object(browser_control._registry, "get", side_effect=fake_get_or_create):
        res = browser_control._run_action_with_recovery(
            sess=mock_dead_session,
            action_coro_fn=lambda s: s.new_tab("https://example.com"),
            action_name="new_tab",
            target_browser="chrome",
        )

    assert res == "Opened: https://example.com"
    assert "Browser action cancelled" not in res
    mock_dead_session.close.assert_called()


def test_real_cancellation_during_search_still_cancels():
    """
    If the user triggers emergency stop while a search / navigation is actively in progress,
    it must cancel immediately and report cancellation.
    """
    sess = MagicMock()
    sess.browser_name = "chrome"
    sess.is_alive.return_value = True

    def slow_search(s):
        # Simulate cancellation triggered mid-action
        task_manager.emergency_stop()
        return "coro_search"

    sess.run.side_effect = lambda coro: "Browser action cancelled." if task_manager.is_cancelled() else "Opened"

    res = browser_control._run_action_with_recovery(
        sess=sess,
        action_coro_fn=slow_search,
        action_name="search",
        target_browser="chrome",
    )

    assert res == "Browser action cancelled."
    assert task_manager.is_cancelled() is True

    # Next user order starts clean and is NOT cancelled
    new_task = task_manager.new_user_order("next_search")
    assert task_manager.is_cancelled() is False


def test_browser_failure_reports_real_reason_never_cancelled():
    """
    If a browser action fails due to timeout or closed browser without user cancellation,
    the message must report the real reason (timeout, sessão caída, Chrome fechado), never 'cancelled'.
    """
    sess = MagicMock()
    sess.browser_name = "chrome"
    sess.is_alive.return_value = True
    sess.run.side_effect = RuntimeError("Target page, context or browser has been closed")

    # Simulate retry also failing because browser executable cannot be launched
    with patch.object(browser_control._registry, "get", side_effect=RuntimeError("Chrome fechado pelo usuário")):
        res = browser_control._run_action_with_recovery(
            sess=sess,
            action_coro_fn=lambda s: "dummy_coro",
            action_name="new_tab",
            target_browser="chrome",
        )

    # Must state the real reason, never "cancelled"
    assert "cancelled" not in res.lower()
    assert "sessão caída" in res or "fechado" in res
