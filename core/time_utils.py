"""
core/time_utils.py — Local timezone resolution and time formatting.

Guarantees that all time and date queries, morning briefings, reminders,
and spoken logs use the system's local Windows timezone (São Luís, America/Fortaleza, UTC-3)
and NEVER default to UTC.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone, timedelta
from typing import Optional

# Default fallback timezone for São Luís / Maranhão / Brasília (UTC-3, no DST)
DEFAULT_TIMEZONE_NAME = "America/Fortaleza"
DEFAULT_OFFSET_HOURS = -3
DEFAULT_TIMEZONE = timezone(timedelta(hours=DEFAULT_OFFSET_HOURS), name=DEFAULT_TIMEZONE_NAME)

_cached_tz: Optional[timezone] = None


def get_windows_tz_offset() -> timedelta:
    """Read Windows Registry or system time library to get local timezone offset.
    Ignores Daylight Saving Time (DST) if not actively observed.
    Falls back to America/Fortaleza (UTC-3).
    """
    # 1. Try Windows Registry TimeZoneInformation
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation"
            ) as key:
                bias = winreg.QueryValueEx(key, "Bias")[0]
                # Windows Bias is in minutes added to local time to reach UTC:
                # UTC = Local + Bias  =>  Local = UTC - Bias
                # For UTC-3, Bias is +180 minutes, so offset = -180 minutes = -3 hours
                active_bias = bias
                try:
                    # If daylight saving is disabled/abolished, DynamicDaylightTimeDisabled is 1
                    dst_disabled = winreg.QueryValueEx(key, "DynamicDaylightTimeDisabled")[0]
                    if not dst_disabled:
                        active_bias = winreg.QueryValueEx(key, "ActiveTimeBias")[0]
                except Exception:
                    pass
                return timedelta(minutes=-active_bias)
        except Exception:
            pass

    # 2. Try time.timezone / time.altzone
    try:
        # In Brazil, daylight saving was abolished (time.daylight == 0)
        if time.daylight and time.localtime().tm_isdst > 0:
            return timedelta(seconds=-time.altzone)
        return timedelta(seconds=-time.timezone)
    except Exception:
        pass

    # 3. Fallback to UTC-3 (America/Fortaleza / São Luís)
    return timedelta(hours=DEFAULT_OFFSET_HOURS)


def get_local_timezone() -> timezone:
    """Return local timezone object, defaulting to America/Fortaleza (UTC-3)."""
    global _cached_tz
    if _cached_tz is not None:
        return _cached_tz

    try:
        offset = get_windows_tz_offset()
        # Verify offset is reasonable (-12h to +14h)
        if timedelta(hours=-12) <= offset <= timedelta(hours=14):
            _cached_tz = timezone(offset, name=DEFAULT_TIMEZONE_NAME)
            return _cached_tz
    except Exception:
        pass

    _cached_tz = DEFAULT_TIMEZONE
    return _cached_tz


def set_local_timezone(tz: timezone) -> None:
    """Explicitly override timezone (useful for testing)."""
    global _cached_tz
    _cached_tz = tz


def reset_local_timezone() -> None:
    """Reset cached timezone to force re-detection."""
    global _cached_tz
    _cached_tz = None


def get_local_now() -> datetime:
    """Get current datetime localized to the system's timezone (never UTC)."""
    tz = get_local_timezone()
    return datetime.now(tz)


def get_current_time_str(fmt: str = "%H:%M") -> str:
    """Return current local time string (e.g. '19:20')."""
    return get_local_now().strftime(fmt)


def get_current_date_str(fmt: str = "%Y-%m-%d") -> str:
    """Return current local date string (e.g. '2026-10-19')."""
    return get_local_now().strftime(fmt)


def get_current_time_speech() -> str:
    """Return natural Portuguese spoken time in local timezone."""
    now = get_local_now()
    horas = now.hour
    minutos = now.minute
    if minutos == 0:
        tempo = f"{horas} horas em ponto"
    elif minutos == 1:
        tempo = f"{horas} e um"
    else:
        tempo = f"{horas} horas e {minutos} minutos"
    return f"Agora são {tempo} no horário de São Luís (horário local, UTC-3)."


def get_time_prompt_context() -> str:
    """Build detailed local time & date context block for LLM system prompt.
    Explicitly instructs the model to use the local timezone (UTC-3) and NEVER UTC.
    """
    now = get_local_now()
    time_24 = now.strftime("%H:%M")
    time_12 = now.strftime("%I:%M %p")
    date_iso = now.strftime("%Y-%m-%d")

    # Brazilian Portuguese weekday and month names
    dias = ["Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira", "Sexta-feira", "Sábado", "Domingo"]
    meses = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
    dia_semana = dias[now.weekday()]
    mes_nome = meses[now.month - 1]
    data_extenso = f"{dia_semana}, {now.day} de {mes_nome} de {now.year}"

    return (
        f"[CURRENT DATE & TIME — LOCAL TIMEZONE]\n"
        f"Timezone: America/Fortaleza (São Luís / Brasília, UTC-3, sem horário de verão)\n"
        f"Current Local Time: {time_24} ({time_12})\n"
        f"Current Local Date: {data_extenso} ({date_iso})\n"
        f"CRITICAL TIME RULE: When the user asks 'Que horas são?', 'que dia é hoje?', or anything "
        f"about the time or date, ALWAYS answer using this LOCAL TIME ({time_24}). "
        f"NEVER use or mention UTC. Do not convert to UTC.\n\n"
    )
