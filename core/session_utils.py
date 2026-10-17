"""
core/session_utils.py — session supervisors and error classifiers for Gemini Live.
No external dependencies.
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable, Coroutine, Any, Optional


async def supervised(
    name: str,
    factory: Callable[[], Coroutine[Any, Any, Any]],
    log: Optional[Callable[[str], None]] = None,
) -> None:
    """Supervise a background task inside a session.

    Executes factory() and awaits the resulting coroutine.
    If an Exception occurs (never on CancelledError):
      - Logs the failure.
      - Restarts the task with exponential backoff: min(2**n, 60) seconds.
      - If the task was stable for >= 60 seconds before failing, n is reset to 0.
    If the coroutine finishes normally, supervised returns cleanly.
    CancelledError propagates immediately, allowing clean session unwinding.
    """
    n = 0
    while True:
        start_time = time.monotonic()
        try:
            coro = factory()
            await coro
            # If the coroutine finishes normally without error, exit supervisor
            return
        except asyncio.CancelledError:
            # Let task cancellation propagate out (e.g. TaskGroup shutdown)
            raise
        except Exception as e:
            run_duration = time.monotonic() - start_time
            if run_duration >= 60.0:
                n = 0

            delay = min(2 ** n, 60)
            n += 1

            msg = f"[Supervisor] Task '{name}' failed ({e}). Restarting in {delay}s (attempt {n})."
            if log:
                try:
                    log(msg)
                except Exception:
                    pass
            else:
                print(msg)

            await asyncio.sleep(delay)


def classify_live_error(err_str: str) -> str:
    """Classify a Gemini Live error string into a standardized category.

    Categories:
      - 'bad_key': Invalid API key or closed with 1007 (evaluated FIRST).
      - 'resume_rejected': Resumption handle rejected or expired.
      - 'proactive_rejected': Proactive audio not supported.
      - 'tuning_rejected': Live tuning parameters rejected.
      - 'network': Connection/socket/network failures and timeouts.
      - 'other': Any unclassified error.
    """
    if not err_str:
        return "other"

    s = err_str.lower()

    # 1. Bad API Key MUST be evaluated before generic INVALID_ARGUMENT checks.
    if "api key not valid" in s or "1007" in err_str:
        return "bad_key"

    # 2. Resumption handle rejected
    if "resum" in s or "handle" in s or "not_found" in err_str:
        return "resume_rejected"

    # 3. Proactive audio rejected
    if "proactiv" in s:
        return "proactive_rejected"

    # 4. Live tuning knobs rejected (preview API drift or unsupported fields)
    if (
        "realtime_input" in s
        or "media_resolution" in s
        or "thinking" in s
        or "invalid_argument" in err_str
        or "unknown name" in s
        or "unexpected keyword" in s
    ):
        return "tuning_rejected"

    # 5. Network / timeout errors
    if any(k in s for k in (
        "timeouterror", "timed out", "getaddrinfo", "cancellederror",
        "connectionrefusederror", "oserror", "cannot connect",
        "connection reset", "broken pipe",
    )):
        return "network"

    return "other"
