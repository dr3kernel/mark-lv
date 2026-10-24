"""
core/session_utils.py — session supervisors and error classifiers for Gemini Live.
No external dependencies.
"""

from __future__ import annotations

import asyncio
import re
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


def classify_live_error(
    err_str: Optional[str] = None,
    e: Optional[BaseException] = None,
    close_code: Optional[int] = None,
) -> str:
    """Classify a Gemini Live error string into a standardized category.

    Categories:
      - 'bad_key': Invalid API key or closed with 1007 (evaluated FIRST).
      - 'resume_rejected': Resumption handle rejected or expired.
      - 'policy_abort': Session closed due to code 1008 or policy violation.
      - 'proactive_rejected': Proactive audio not supported.
      - 'tuning_rejected': Live tuning parameters rejected.
      - 'network': Connection/socket/network failures and timeouts.
      - 'other': Any unclassified error.
    """
    texts = []
    if err_str:
        texts.append(str(err_str))
    if e is not None:
        texts.append(str(e))
        texts.append(repr(e))
        if hasattr(e, "exceptions"):
            for sub_e in getattr(e, "exceptions", []):
                texts.append(str(sub_e))
                texts.append(repr(sub_e))

    full_text = " ".join(texts)
    if not full_text:
        return "other"

    s = full_text.lower()
    code = close_code
    if code is None:
        code = extract_close_code(e, full_text)

    # 1. Bad API Key MUST be evaluated before generic INVALID_ARGUMENT checks.
    if "api key not valid" in s or code == 1007 or "1007" in full_text:
        return "bad_key"

    # 1.5 GoAway signal from Gemini Live
    if "goaway" in s or "go_away" in s or "go away" in s:
        return "voluntary_reconnect"

    # 2. Resumption handle rejected
    # Avoid matching 'unhandled' from Python's ExceptionGroup ("unhandled errors in a TaskGroup").
    # Matches whole word \bhandle\b or explicit resumption keywords.
    if (
        re.search(r"\bresum", s)
        or re.search(r"\bhandle\b", s)
        or "resumption_handle" in s
        or "invalid_handle" in s
        or re.search(r"\bnot_found\b", s)
    ):
        return "resume_rejected"

    # 3. Policy abort (code 1008 / policy violation)
    if code == 1008 or "1008" in full_text or "policy violation" in s or "policy_violation" in s:
        return "policy_abort"

    # 4. Proactive audio rejected
    if "proactiv" in s:
        return "proactive_rejected"

    # 5. Live tuning knobs rejected (preview API drift or unsupported fields)
    if (
        "realtime_input" in s
        or "media_resolution" in s
        or "thinking" in s
        or "invalid_argument" in full_text
        or "unknown name" in s
        or "unexpected keyword" in s
    ):
        return "tuning_rejected"

    # 6. Network / timeout errors (includes code 1006 abnormal closure, WinError 1236, socket aborts)
    if code == 1006 or any(k in s for k in (
        "1006", "abnormal closure", "connectionabortederror", "connection aborted",
        "winerror 1236", "1236", "timeouterror", "timed out", "getaddrinfo",
        "cancellederror", "connectionrefusederror", "oserror", "cannot connect",
        "connection reset", "broken pipe", "connectionclosederror", "connection closed",
        "no close frame",
    )):
        return "network"

    return "other"


def extract_close_code(e: Optional[BaseException] = None, err_str: str = "") -> Optional[int]:
    """Extract WebSocket or RPC close code if available."""
    if e is not None:
        for attr in ("code", "close_code"):
            val = getattr(e, attr, None)
            if isinstance(val, int):
                return val
        if hasattr(e, "exceptions"):
            for sub_e in getattr(e, "exceptions", []):
                val = extract_close_code(sub_e)
                if val is not None:
                    return val
    text = err_str or (str(e) if e is not None else "")
    if text:
        match = re.search(r"\b(100[0-9]|101[0-5]|4\d{3})\b", text)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                pass
    return None
