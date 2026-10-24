"""
core/spotify_launcher.py — Spotify track launcher for JARVIS Mark LV startup.

Features:
- Launches target track via Windows protocol handler (spotify:track:<id>).
- Fallback: opens the web track URL in the default browser if the URI handler fails.
- Non-blocking: executes via asyncio.to_thread.
- Error isolation: returns (success, error_message) without raising unhandled exceptions.
"""

from __future__ import annotations

import asyncio
import logging
import os
import webbrowser
from typing import Tuple, Optional

logger = logging.getLogger("jarvis")

SPOTIFY_TRACK_ID = "08mG3Y1vljYA6bvDt4Wqkj"
SPOTIFY_TRACK_URI = f"spotify:track:{SPOTIFY_TRACK_ID}"
SPOTIFY_WEB_URL = f"https://open.spotify.com/track/{SPOTIFY_TRACK_ID}"


def launch_spotify_track_sync(
    track_id: str = SPOTIFY_TRACK_ID,
) -> Tuple[bool, Optional[str]]:
    """
    Synchronously launches a Spotify track using the desktop app URI with
    fallback to opening the web URL in the default browser.
    Returns (success, error_message).
    """
    uri = f"spotify:track:{track_id}"
    web_url = f"https://open.spotify.com/track/{track_id}"

    # 1. Attempt desktop URI via os.startfile (Windows)
    if hasattr(os, "startfile"):
        try:
            os.startfile(uri)
            return True, None
        except Exception as e:
            logger.info(f"[Spotify] URI {uri} failed ({e}), falling back to browser.")

    # 2. Fallback to default browser
    try:
        opened = webbrowser.open(web_url)
        if opened:
            return True, None
        return False, "Falha ao abrir Spotify no aplicativo e no navegador"
    except Exception as e:
        logger.warning(f"[Spotify] Browser fallback failed: {e}")
        return False, f"Falha ao abrir Spotify ({type(e).__name__})"


def is_spotify_running() -> bool:
    """Check if spotify.exe is currently running on the system."""
    if os.name != "nt":
        return False
    try:
        import subprocess
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq spotify.exe"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        return "spotify.exe" in (res.stdout or "").lower()
    except Exception:
        try:
            from pycaw.pycaw import AudioUtilities
            for s in AudioUtilities.GetAllSessions():
                if s.Process and "spotify" in s.Process.name().lower():
                    return True
        except Exception:
            pass
        return False


def launch_spotify_early(track_id: str = SPOTIFY_TRACK_ID) -> Tuple[bool, Optional[str]]:
    """
    Launch Spotify in the earliest boot stage.
    If already running, reuses the running instance with the track URI.
    """
    already_running = is_spotify_running()
    if already_running:
        logger.info("[Spotify] Instância já em execução — reaproveitando.")
    else:
        logger.info("[Spotify] Iniciando Spotify precocemente na primeira etapa do boot...")
    return launch_spotify_track_sync(track_id)


def is_spotify_playing() -> bool:
    """Check if Spotify audio session is present/playing."""
    try:
        from pycaw.pycaw import AudioUtilities
        for session in AudioUtilities.GetAllSessions():
            if session.Process and "spotify" in session.Process.name().lower():
                return True
    except Exception:
        pass
    return False


async def launch_spotify_track(
    track_id: str = SPOTIFY_TRACK_ID,
) -> Tuple[bool, Optional[str]]:
    """Asynchronously launches the Spotify track without blocking the event loop."""
    return await asyncio.to_thread(launch_spotify_track_sync, track_id)


_ducked_sessions: dict = {}


def duck_spotify_volume(duck_level: float = 0.20) -> bool:
    """
    Lower Spotify (and browser) audio session volume during assistant speech.
    Returns True if any sessions were ducked.
    """
    global _ducked_sessions
    try:
        from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
        sessions = AudioUtilities.GetAllSessions()
        for session in sessions:
            if session.Process:
                pname = session.Process.name().lower()
                if "spotify" in pname or "chrome" in pname or "msedge" in pname:
                    try:
                        vol = session._ctl.QueryInterface(ISimpleAudioVolume)
                        orig = vol.GetMasterVolume()
                        _ducked_sessions[session.Process.pid] = (vol, orig)
                        vol.SetMasterVolume(duck_level, None)
                    except Exception:
                        pass
        return bool(_ducked_sessions)
    except Exception as e:
        logger.debug(f"[Spotify] Volume ducking unavailable: {e}")
        return False


def restore_spotify_volume() -> bool:
    """
    Restore previously ducked audio sessions to their original volume.
    """
    global _ducked_sessions
    restored = False
    try:
        for pid, (vol, orig) in list(_ducked_sessions.items()):
            try:
                vol.SetMasterVolume(orig, None)
                restored = True
            except Exception:
                pass
        _ducked_sessions.clear()
        return restored
    except Exception as e:
        logger.debug(f"[Spotify] Volume restore error: {e}")
        _ducked_sessions.clear()
        return False

