"""
tests/test_timezone_and_counting.py

Comprehensive tests for:
- BUG 1: Native speech counting without external files/tools, and clean stop mid-count without residual flag.
- BUG 2: System local timezone (São Luís, America/Fortaleza, UTC-3, never UTC), DST handling, local midnight date rollover, briefing and reminder time.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

import pytest

from core.time_utils import (
    DEFAULT_TIMEZONE_NAME,
    DEFAULT_OFFSET_HOURS,
    get_windows_tz_offset,
    get_local_timezone,
    set_local_timezone,
    reset_local_timezone,
    get_local_now,
    get_current_time_str,
    get_current_date_str,
    get_current_time_speech,
    get_time_prompt_context,
)
from actions.file_controller import file_controller as file_controller_exec
from actions.file_processor import TOOL as FILE_PROCESSOR_TOOL
from core.task_manager import TaskManager


class TestTimezoneResolution(unittest.TestCase):
    def setUp(self):
        reset_local_timezone()

    def tearDown(self):
        reset_local_timezone()

    def test_windows_timezone_or_fallback_is_utc_minus_three(self):
        """Offset on this machine or fallback must be UTC-3 (-180 minutes)."""
        offset = get_windows_tz_offset()
        # UTC-3 is -3 hours (-10800 seconds)
        assert offset.total_seconds() == -3 * 3600

    def test_local_timezone_is_never_utc(self):
        """Local timezone must not be UTC (offset must not be 0)."""
        tz = get_local_timezone()
        now = datetime.now(tz)
        offset = now.utcoffset()
        assert offset is not None
        assert offset.total_seconds() == -3 * 3600, f"Expected UTC-3, got {offset}"

    def test_fallback_to_america_fortaleza_when_registry_fails(self):
        """When registry and time module fail, fallback to America/Fortaleza (UTC-3)."""
        with patch("sys.platform", "linux"), patch("time.timezone", 0), patch("time.daylight", 0):
            # simulate fallback
            reset_local_timezone()
            with patch("core.time_utils.get_windows_tz_offset", return_value=timedelta(hours=-3)):
                tz = get_local_timezone()
                now = datetime.now(tz)
                assert now.utcoffset() == timedelta(hours=-3)

    def test_dst_ignored_when_disabled(self):
        """In Brazil, daylight saving is disabled. Offset remains UTC-3 regardless of season."""
        # Simulated registry with DynamicDaylightTimeDisabled=1 and Bias=180
        mock_winreg = MagicMock()
        mock_key = MagicMock()
        mock_winreg.OpenKey.return_value.__enter__.return_value = mock_key

        def query_val(key, val_name):
            if val_name == "Bias":
                return (180, 4)
            if val_name == "DynamicDaylightTimeDisabled":
                return (1, 4)
            if val_name == "ActiveTimeBias":
                return (120, 4)  # Would be UTC-2 if DST was active
            raise FileNotFoundError

        mock_winreg.QueryValueEx.side_effect = query_val

        with patch.dict("sys.modules", {"winreg": mock_winreg}), patch("sys.platform", "win32"):
            offset = get_windows_tz_offset()
            # Since dst_disabled=1, Bias (180) is used -> -180m = -3h
            assert offset == timedelta(minutes=-180)

    def test_local_midnight_date_rollover(self):
        """Date rolls over at local midnight (23:59:59 -> 00:00:00), not UTC midnight (21:00 local)."""
        tz_local = timezone(timedelta(hours=-3), name="America/Fortaleza")
        set_local_timezone(tz_local)

        # 2026-10-19 23:59:59 local (UTC is 2026-10-20 02:59:59)
        dt_before_midnight = datetime(2026, 10, 19, 23, 59, 59, tzinfo=tz_local)
        # 2026-10-20 00:00:01 local
        dt_after_midnight = datetime(2026, 10, 20, 0, 0, 1, tzinfo=tz_local)

        with patch("core.time_utils.get_local_now", return_value=dt_before_midnight):
            assert get_current_date_str("%Y-%m-%d") == "2026-10-19"
            assert get_current_time_str("%H:%M") == "23:59"

        with patch("core.time_utils.get_local_now", return_value=dt_after_midnight):
            assert get_current_date_str("%Y-%m-%d") == "2026-10-20"
            assert get_current_time_str("%H:%M") == "00:00"

    def test_get_current_time_speech_format(self):
        """Speech must contain local hour, minute, and mention São Luís / UTC-3, never UTC."""
        tz_local = timezone(timedelta(hours=-3), name="America/Fortaleza")
        fixed_dt = datetime(2026, 10, 19, 19, 15, 0, tzinfo=tz_local)

        with patch("core.time_utils.get_local_now", return_value=fixed_dt):
            speech = get_current_time_speech()
            assert "19 horas e 15 minutos" in speech
            assert "São Luís" in speech
            assert "UTC-3" in speech
            assert "UTC" not in speech.replace("UTC-3", "")

    def test_get_time_prompt_context_contains_local_time_and_anti_utc_rule(self):
        """LLM prompt context must clearly instruct UTC-3 and prohibit UTC."""
        tz_local = timezone(timedelta(hours=-3), name="America/Fortaleza")
        fixed_dt = datetime(2026, 10, 19, 19, 30, 0, tzinfo=tz_local)

        with patch("core.time_utils.get_local_now", return_value=fixed_dt):
            ctx = get_time_prompt_context()
            assert "19:30" in ctx
            assert "America/Fortaleza" in ctx
            assert "NEVER use or mention UTC" in ctx


class TestCountingAndFiles(unittest.TestCase):
    def test_file_controller_does_not_intercept_counting_request(self):
        """Calling file_controller with count but no action returns speech redirect, never file missing error."""
        res = file_controller_exec({"count": 50})
        assert "Counting numbers aloud is a direct speech response" in res
        assert "missing" not in res.lower()
        assert "arquivo em falta" not in res.lower()

    def test_file_processor_tool_description_excludes_counting(self):
        """file_processor tool schema explicitly disallows counting out loud."""
        desc = FILE_PROCESSOR_TOOL["description"]
        assert "NEVER call this tool for counting numbers out loud" in desc

    def test_stop_mid_counting_cancels_cleanly_without_residual_flag(self):
        """
        When counting (or any long speech) is interrupted by stop_all(),
        active task is cancelled, audio is stopped via callback, and subsequent task starts with clean flag.
        """
        tm = TaskManager()

        # Step 1: Start counting task
        count_task = tm.create_task("count_1_to_50")
        assert not count_task.is_cancelled()

        # Mock audio engine registered as cancel callback
        mock_audio = MagicMock()
        mock_audio.is_speaking.return_value = True
        tm.register_cancel_callback(lambda: (mock_audio.stop(), mock_audio.clear_queue()))

        # Stop detector triggers stop_all
        tm.stop_all(reason="Pare por voz durante contagem")

        # Mid-count task is cancelled and audio is stopped
        assert count_task.is_cancelled()
        mock_audio.stop.assert_called_once()
        mock_audio.clear_queue.assert_called_once()

        # Step 2: Immediate new order starts with completely clean state
        new_task = tm.create_task("say_hello")
        assert not new_task.is_cancelled()
        assert not tm.is_cancelled()
