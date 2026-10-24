"""
tests/test_spotify_launcher.py — Tests for Spotify track launcher and direct briefing integration.
Guarantees:
- Offline only: all OS calls (os.startfile, webbrowser.open) are mocked.
- Verifies exact Track ID (08mG3Y1vljYA6bvDt4Wqkj), URI, and fallback URL.
- Verifies startfile execution and fallback to default browser on failure.
- Verifies error reporting without raising unhandled exceptions.
- Verifies async wrapper execution.
"""

import asyncio
import os
from unittest.mock import patch, MagicMock, AsyncMock
import pytest

from core.spotify_launcher import (
    SPOTIFY_TRACK_ID,
    SPOTIFY_TRACK_URI,
    SPOTIFY_WEB_URL,
    launch_spotify_track_sync,
    launch_spotify_track,
)


def test_spotify_constants():
    """Verify track ID matches user URL, along with corresponding URI and fallback URL."""
    expected_id = "08mG3Y1vljYA6bvDt4Wqkj"
    assert SPOTIFY_TRACK_ID == expected_id
    assert SPOTIFY_TRACK_URI == f"spotify:track:{expected_id}"
    assert SPOTIFY_WEB_URL == f"https://open.spotify.com/track/{expected_id}"


def test_launch_spotify_track_sync_startfile_success():
    """On Windows, if os.startfile succeeds, returns (True, None)."""
    with patch("os.startfile", create=True) as mock_startfile:
        ok, err = launch_spotify_track_sync()
        assert ok is True
        assert err is None
        mock_startfile.assert_called_once_with("spotify:track:08mG3Y1vljYA6bvDt4Wqkj")


def test_launch_spotify_track_sync_fallback_to_browser():
    """If os.startfile raises OSError, falls back to opening browser URL."""
    with patch("os.startfile", side_effect=OSError("No application associated with URI")):
        with patch("webbrowser.open", return_value=True) as mock_browser:
            ok, err = launch_spotify_track_sync()
            assert ok is True
            assert err is None
            mock_browser.assert_called_once_with("https://open.spotify.com/track/08mG3Y1vljYA6bvDt4Wqkj")


def test_launch_spotify_track_sync_both_fail():
    """If both os.startfile and browser fallback fail, returns (False, err_msg)."""
    with patch("os.startfile", side_effect=OSError("URI failed")):
        with patch("webbrowser.open", side_effect=RuntimeError("Browser launch failed")):
            ok, err = launch_spotify_track_sync()
            assert ok is False
            assert "Falha ao abrir Spotify" in err


def test_launch_spotify_track_async():
    """Verify async wrapper runs without blocking event loop."""
    with patch("core.spotify_launcher.launch_spotify_track_sync", return_value=(True, None)) as mock_sync:
        ok, err = asyncio.run(launch_spotify_track())
        assert ok is True
        assert err is None
        mock_sync.assert_called_once()


@pytest.mark.asyncio
async def test_send_startup_briefing_direct_flow():
    """Verify briefing delivers directly in a single turn without waiting speech."""
    from main import JarvisLive
    from core.briefing_data import BriefingData, WeatherInfo, NewsItem

    mock_briefing = BriefingData(
        weather=WeatherInfo(temp_c=29.0, apparent_temp_c=32.0, condition="céu limpo"),
        news=[NewsItem("Notícia 1", "G1", "https://g1.globo.com/1", "18/10 10:00", 1.0, True)],
        failed_services=[],
    )

    dummy_self = MagicMock()
    dummy_self.session = MagicMock()
    dummy_self.session.send_client_content = AsyncMock()
    dummy_self.ui = MagicMock()

    with patch("main.load_briefing_cache", return_value=None):
        with patch("main.fetch_briefing_data", AsyncMock(return_value=mock_briefing)):
            with patch("main.launch_spotify_track", AsyncMock(return_value=(False, "Spotify indisponível (falha ao abrir aplicativo)"))):
                with patch("main.load_memory", return_value={"identity": {"name": "Sir", "language": "pt-BR"}}):
                    with patch("main.pop_last_session", return_value=None):
                        await JarvisLive._send_startup_briefing(dummy_self)

    # Must be called EXACTLY ONCE (no Phase 1 waiting speech!)
    assert dummy_self.session.send_client_content.call_count == 1

    call_args = dummy_self.session.send_client_content.call_args
    sent_turn = call_args.kwargs.get("turns") or call_args.args[0]
    prompt_text = sent_turn["parts"][0]["text"]

    # Verify direct briefing prompt contains Spotify failure and direct instructions
    assert "Spotify indisponível" in prompt_text
    assert "sem fala de espera" in prompt_text
    assert "sem dizer frases de espera" in prompt_text
    assert "fetching today" not in prompt_text.lower()
    assert dummy_self.ui.show_content.call_count == 1


@pytest.mark.asyncio
async def test_send_startup_briefing_cached_flow():
    """Verify cached briefing is delivered immediately and refreshes in background."""
    from main import JarvisLive
    from core.briefing_data import BriefingData, WeatherInfo, NewsItem

    cached = BriefingData(
        weather=WeatherInfo(temp_c=28.0, apparent_temp_c=31.0, condition="céu limpo"),
        news=[NewsItem("Notícia Cache", "G1", "https://g1.globo.com/c", "19/10 08:00", 0.5, True)],
        failed_services=[],
    )

    dummy_self = MagicMock()
    dummy_self.session = MagicMock()
    dummy_self.session.send_client_content = AsyncMock()
    dummy_self.ui = MagicMock()
    dummy_self._refresh_briefing_background = AsyncMock()

    with patch("main.load_briefing_cache", return_value=cached):
        with patch("main.launch_spotify_track", AsyncMock(return_value=(True, None))):
            with patch("main.load_memory", return_value={"identity": {"name": "Sir", "language": "pt-BR"}}):
                with patch("main.pop_last_session", return_value=None):
                    await JarvisLive._send_startup_briefing(dummy_self)

    assert dummy_self.session.send_client_content.call_count == 1
    assert dummy_self.ui.show_content.call_count == 1
    dummy_self._refresh_briefing_background.assert_called_once()



def test_duck_and_restore_spotify_volume():
    """Verify duck_spotify_volume lowers volume to target duck_level and restore_spotify_volume restores it."""
    from core.spotify_launcher import duck_spotify_volume, restore_spotify_volume, _ducked_sessions

    mock_vol = MagicMock()
    mock_vol.GetMasterVolume.return_value = 0.85

    mock_proc = MagicMock()
    mock_proc.pid = 1234
    mock_proc.name.return_value = "Spotify.exe"

    mock_session = MagicMock()
    mock_session.Process = mock_proc
    mock_session._ctl.QueryInterface.return_value = mock_vol

    with patch("pycaw.pycaw.AudioUtilities.GetAllSessions", return_value=[mock_session]):
        # Test Duck
        ducked = duck_spotify_volume(duck_level=0.20)
        assert ducked is True
        mock_vol.SetMasterVolume.assert_called_with(0.20, None)
        assert 1234 in _ducked_sessions

        # Test Restore
        restored = restore_spotify_volume()
        assert restored is True
        mock_vol.SetMasterVolume.assert_called_with(0.85, None)
        assert len(_ducked_sessions) == 0


def test_set_speaking_ducks_and_restores_volume():
    """Verify that JarvisLive.set_speaking triggers volume ducking on True and restore on False."""
    from main import JarvisLive
    live = JarvisLive.__new__(JarvisLive)
    live._speaking_lock = MagicMock()
    live._out_latency = 0.05
    live._tail_until = 0.0
    live._out_level = 0.0
    live.ui = MagicMock()

    with patch("main.duck_spotify_volume") as mock_duck:
        with patch("main.restore_spotify_volume") as mock_restore:
            live.set_speaking(True)
            assert live._is_speaking is True
            # Allow background thread to run
            import time
            time.sleep(0.05)
            assert mock_duck.called is True

            live.set_speaking(False)
            assert live._is_speaking is False
            time.sleep(0.05)
            assert mock_restore.called is True


def test_ensure_single_instance_duplicate_detection():
    """Verify ensure_single_instance allows first launch and halts duplicate instances."""
    from main import ensure_single_instance

    with patch("ctypes.windll.kernel32.CreateMutexW", return_value=101):
        with patch("ctypes.windll.kernel32.GetLastError", return_value=0):
            first = ensure_single_instance("TEST_UNIQUE_ID_FIRST")
            assert first is True

    with patch("ctypes.windll.kernel32.CreateMutexW", return_value=102):
        with patch("ctypes.windll.kernel32.GetLastError", return_value=183):  # ERROR_ALREADY_EXISTS
            with patch("ctypes.windll.user32.FindWindowW", return_value=555):
                with patch("ctypes.windll.user32.SetForegroundWindow") as mock_set_fg:
                    second = ensure_single_instance("TEST_UNIQUE_ID_SECOND")
                    assert second is False
                    assert mock_set_fg.called is True


