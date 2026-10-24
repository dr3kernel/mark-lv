"""
tests/test_window_manager.py

Comprehensive tests for actions/window_manager.py:
- Layout calculations for 2, 3, and 4 windows (split, columns, grid) on non-fixed work area.
- Multi-monitor work area detection and target monitor selection.
- Voice keyword matching (navegador, dashboard, código, terminal).
- Window tiling and restoration of previous layout (undo).
- Off-screen window recovery.
- TaskManager cancellation compliance.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import pytest

from actions.window_manager import (
    calculate_layout_slots,
    match_windows_by_keywords,
    tile_windows,
    restore_previous_layout,
    recover_offscreen_windows,
    execute_window_manager,
    _layout_history,
)
from core.task_manager import TaskManager


class TestWindowLayouts(unittest.TestCase):
    def setUp(self):
        _layout_history.clear()

    def test_calculate_slots_2_windows_side_by_side(self):
        """2 windows side-by-side must each occupy 50% width and 100% height."""
        work_area = (0, 0, 1920, 1040)
        slots = calculate_layout_slots(work_area, count=2, layout_type="split")
        assert len(slots) == 2
        # Slot 1: left half
        assert slots[0] == (0, 0, 960, 1040)
        # Slot 2: right half
        assert slots[1] == (960, 0, 960, 1040)

    def test_calculate_slots_2_windows_horizontal(self):
        """2 windows top/bottom split."""
        work_area = (0, 0, 1920, 1040)
        slots = calculate_layout_slots(work_area, count=2, layout_type="horizontal")
        assert len(slots) == 2
        assert slots[0] == (0, 0, 1920, 520)
        assert slots[1] == (0, 520, 1920, 520)

    def test_calculate_slots_3_windows_classic(self):
        """3 windows classic: 1 large left (50%), 2 stacked on right (25% each)."""
        work_area = (0, 0, 1920, 1040)
        slots = calculate_layout_slots(work_area, count=3, layout_type="split")
        assert len(slots) == 3
        # Left main
        assert slots[0] == (0, 0, 960, 1040)
        # Top right
        assert slots[1] == (960, 0, 960, 520)
        # Bottom right
        assert slots[2] == (960, 520, 960, 520)

    def test_calculate_slots_3_windows_columns(self):
        """3 windows equal vertical columns."""
        work_area = (0, 0, 1800, 900)
        slots = calculate_layout_slots(work_area, count=3, layout_type="columns")
        assert len(slots) == 3
        assert slots[0] == (0, 0, 600, 900)
        assert slots[1] == (600, 0, 600, 900)
        assert slots[2] == (1200, 0, 600, 900)

    def test_calculate_slots_4_windows_grid(self):
        """4 windows 2x2 grid."""
        work_area = (0, 0, 1920, 1080)
        slots = calculate_layout_slots(work_area, count=4, layout_type="grid")
        assert len(slots) == 4
        assert slots[0] == (0, 0, 960, 540)         # Top-Left
        assert slots[1] == (960, 0, 960, 540)       # Top-Right
        assert slots[2] == (0, 540, 960, 540)       # Bottom-Left
        assert slots[3] == (960, 540, 960, 540)     # Bottom-Right

    def test_non_fixed_work_area_offset(self):
        """Calculations properly offset when work area does not start at (0, 0)."""
        work_area = (100, 50, 1100, 850) # w=1000, h=800
        slots = calculate_layout_slots(work_area, count=2)
        assert slots[0] == (100, 50, 500, 800)
        assert slots[1] == (600, 50, 500, 800)


class TestWindowMatchingAndTiling(unittest.TestCase):
    def setUp(self):
        _layout_history.clear()

    @patch("actions.window_manager.get_visible_windows")
    def test_match_windows_by_keywords(self, mock_get_win):
        mock_get_win.return_value = [
            {"hwnd": 101, "title": "Google Chrome - New Tab", "rect": (0, 0, 800, 600)},
            {"hwnd": 102, "title": "JARVIS — MARK LV", "rect": (100, 100, 900, 700)},
            {"hwnd": 103, "title": "Mark-LV-main - Visual Studio Code", "rect": (200, 200, 1000, 800)},
        ]

        # Match "navegador" and "dashboard"
        matched = match_windows_by_keywords(["navegador", "dashboard"], max_count=2)
        assert len(matched) == 2
        assert matched[0]["hwnd"] == 101
        assert matched[1]["hwnd"] == 102

    @patch("actions.window_manager.ctypes.windll.user32")
    @patch("actions.window_manager.get_window_rect")
    @patch("actions.window_manager.get_target_monitor_work_area", return_value=(0, 0, 1920, 1080))
    @patch("actions.window_manager.match_windows_by_keywords")
    def test_tile_windows_and_restore_layout(self, mock_match, mock_work, mock_rect, mock_user32):
        # Two mock windows
        mock_match.return_value = [
            {"hwnd": 1001, "title": "Navegador", "rect": (50, 50, 850, 650)},
            {"hwnd": 1002, "title": "Dashboard", "rect": (200, 200, 1000, 800)},
        ]

        def fake_get_rect(hwnd):
            if hwnd == 1001:
                return (50, 50, 850, 650)
            return (200, 200, 1000, 800)

        mock_rect.side_effect = fake_get_rect
        mock_user32.IsIconic.return_value = 0
        mock_user32.IsWindow.return_value = 1

        # Tile windows
        res = tile_windows(count=2, app_names=["navegador", "dashboard"])
        assert "Tela dividida em 2 janelas" in res
        assert mock_user32.SetWindowPos.call_count == 2
        assert len(_layout_history) == 1

        # Now test restore layout
        res_restore = restore_previous_layout()
        assert "Layout anterior restaurado com sucesso" in res_restore
        assert mock_user32.SetWindowPos.call_count == 4
        assert len(_layout_history) == 0

    @patch("actions.window_manager.task_manager.is_cancelled", return_value=True)
    def test_tile_windows_respects_cancellation(self, mock_cancel):
        """When TaskManager has cancelled flag, window tiling halts immediately."""
        res = tile_windows(count=2)
        assert "cancelada" in res.lower()

    @patch("actions.window_manager.ctypes.windll.user32")
    @patch("actions.window_manager.get_window_rect")
    @patch("actions.window_manager.get_target_monitor_work_area", return_value=(0, 0, 1920, 1080))
    @patch("actions.window_manager.get_visible_windows")
    def test_recover_offscreen_windows(self, mock_get_win, mock_work, mock_rect, mock_user32):
        """Windows located outside virtual screen metrics are repositioned into primary work area."""
        mock_get_win.return_value = [
            {"hwnd": 501, "title": "Lost App 1", "rect": (-4500, -4500, -3500, -3700)},
            {"hwnd": 502, "title": "Normal App", "rect": (100, 100, 800, 600)},
        ]

        def fake_metrics(metric_id):
            # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77, SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
            if metric_id == 76: return 0
            if metric_id == 77: return 0
            if metric_id == 78: return 1920
            if metric_id == 79: return 1080
            return 0

        mock_user32.GetSystemMetrics.side_effect = fake_metrics

        def fake_get_rect(hwnd):
            if hwnd == 501:
                return (-4500, -4500, -3500, -3700)
            return (100, 100, 800, 600)

        mock_rect.side_effect = fake_get_rect
        mock_user32.IsIconic.return_value = 0

        res = recover_offscreen_windows()
        assert "Recuperadas 1 janelas" in res
        assert "Lost App 1" in res
        mock_user32.SetWindowPos.assert_called_once()

    def test_execute_window_manager_dispatcher(self):
        """Tool dispatcher executes tile, restore, recover_offscreen."""
        with patch("actions.window_manager.tile_windows", return_value="tiled"):
            assert execute_window_manager({"action": "tile", "count": 2}) == "tiled"

        with patch("actions.window_manager.restore_previous_layout", return_value="restored"):
            assert execute_window_manager({"action": "restore"}) == "restored"

        with patch("actions.window_manager.recover_offscreen_windows", return_value="recovered"):
            assert execute_window_manager({"action": "recover"}) == "recovered"

    @patch("actions.window_manager.get_visible_windows")
    def test_chrome_multiple_windows_picks_frontmost_or_both(self, mock_get_win):
        """Chrome with 2 windows: picking one selects the top/frontmost; picking two selects both."""
        mock_get_win.return_value = [
            {"hwnd": 201, "title": "Tab 1 - YouTube", "process_name": "chrome.exe", "rect": (0, 0, 800, 600), "z_order": 0, "is_foreground": True},
            {"hwnd": 202, "title": "Tab 2 - GitHub", "process_name": "chrome.exe", "rect": (50, 50, 850, 650), "z_order": 1, "is_foreground": False},
            {"hwnd": 203, "title": "JARVIS — MARK LV", "process_name": "python.exe", "rect": (100, 100, 900, 700), "z_order": 2, "is_foreground": False},
        ]

        # 1 slot chrome + 1 slot dashboard: selects top Chrome (201) and Dashboard (203)
        res = match_windows_by_keywords(["chrome", "dashboard"], max_count=2)
        assert len(res) == 2
        assert res[0]["hwnd"] == 201
        assert res[1]["hwnd"] == 203

        # 2 slots chrome: selects both Chrome windows (201 and 202)
        res2 = match_windows_by_keywords(["chrome", "chrome"], max_count=2)
        assert len(res2) == 2
        assert res2[0]["hwnd"] == 201
        assert res2[1]["hwnd"] == 202

    @patch("actions.window_manager.ctypes.windll.user32")
    @patch("actions.window_manager.get_window_rect", return_value=(0, 0, 800, 600))
    @patch("actions.window_manager.get_mouse_monitor_work_area", return_value=(0, 0, 1920, 1080))
    @patch("actions.window_manager.match_windows_by_keywords")
    @patch("actions.window_manager.verify_window_placement", return_value=(True, "OK"))
    def test_minimized_and_maximized_windows_restored_before_tiling(
        self, mock_verify, mock_match, mock_mouse_work, mock_rect, mock_user32
    ):
        """Windows in maximized or minimized state must receive SW_RESTORE before SetWindowPos."""
        mock_match.return_value = [
            {"hwnd": 301, "title": "Chrome", "process_name": "chrome.exe", "rect": (0, 0, 1920, 1080)},
            {"hwnd": 302, "title": "JARVIS", "process_name": "python.exe", "rect": (0, 0, 800, 600)},
        ]
        # Window 301 is maximized, Window 302 is minimized
        mock_user32.IsIconic.side_effect = lambda hwnd: 1 if hwnd == 302 else 0
        mock_user32.IsZoomed.side_effect = lambda hwnd: 1 if hwnd == 301 else 0

        res = tile_windows(count=2, app_names=["chrome", "dashboard"])
        assert "Tela dividida em 2 janelas" in res
        # Both must have received ShowWindow with SW_RESTORE (9)
        assert mock_user32.ShowWindow.call_count == 2
        for call in mock_user32.ShowWindow.call_args_list:
            assert call[0][1] == 9  # SW_RESTORE

    @patch("actions.window_manager.launch_application_and_wait")
    @patch("actions.window_manager.get_visible_windows")
    def test_closed_app_auto_launches_and_waits(self, mock_get_win, mock_launch):
        """When requested app is not open, it is automatically launched with up to 5s wait."""
        # Initial windows: only Dashboard is open, Chrome is closed
        mock_get_win.return_value = [
            {"hwnd": 401, "title": "JARVIS — MARK LV", "process_name": "python.exe", "rect": (0, 0, 800, 600)},
        ]
        mock_launch.return_value = {
            "hwnd": 402, "title": "Google Chrome", "process_name": "chrome.exe", "rect": (100, 100, 900, 700)
        }

        matched = match_windows_by_keywords(["chrome", "dashboard"], max_count=2, auto_launch=True)
        assert len(matched) == 2
        mock_launch.assert_called_once_with("chrome", timeout_s=5.0)
        assert matched[0]["hwnd"] == 402
        assert matched[1]["hwnd"] == 401

    @patch("actions.window_manager.ctypes.windll.kernel32")
    @patch("actions.window_manager.ctypes.windll.user32")
    def test_verify_window_placement_uac_diagnostic(self, mock_user32, mock_kernel32):
        """When SetWindowPos is blocked by UAC/elevated window, reports exact permission cause."""
        mock_user32.IsWindow.return_value = 1
        mock_user32.IsIconic.return_value = 0

        def fake_get_rect(hwnd, ref):
            rect = ref._obj
            rect.left, rect.top, rect.right, rect.bottom = 200, 200, 1000, 800
            return 1

        mock_user32.GetWindowRect.side_effect = fake_get_rect
        mock_kernel32.GetLastError.return_value = 5  # ERROR_ACCESS_DENIED

        from actions.window_manager import verify_window_placement
        ok, reason = verify_window_placement(999, 0, 0, 960, 1080)
        assert ok is False
        assert "Administrador" in reason or "UAC" in reason
