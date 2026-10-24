"""
core/logger.py — Centralized logging and secret masking for JARVIS.

Features:
- RotatingFileHandler writing to <root>/logs/jarvis.log (5 x 1MB files).
- Safe operation when sys.stdout is None (pythonw.exe / background daemon).
- Secret masking filter & formatter: redacts AIza API keys, Bearer tokens, token=*, pin=*.
- Global exception hooks for sys.excepthook, threading.excepthook, and asyncio loops.
"""
from __future__ import annotations

import asyncio
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import sys
import threading
from typing import Optional

# ── Masking Patterns ─────────────────────────────────────────────────────────

SENSITIVE_PATTERNS = [
    # Google API Key: AIza followed by 35 chars
    (re.compile(r"AIza[0-9A-Za-z_-]{35}"), "AIza[REDACTED]"),
    # Google API Key: new AQ. format
    (re.compile(r"AQ\.[0-9A-Za-z_-]{30,}"), "AQ.[REDACTED]"),
    # Bearer tokens
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    # key=... or key: ... or api_key=... or gemini_api_key=...
    (re.compile(r"(?i)\b((?:gemini_?api_?key|api_?key|key)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # token=... or token: ...
    (re.compile(r"(?i)\b(token[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # pin=... or pin: ...
    (re.compile(r"(?i)\b(pin[\"']?\s*[:=]\s*[\"']?)\d+([\"']?)"), r"\1[REDACTED]\2"),
    # senha=... or senha: ...
    (re.compile(r"(?i)\b(senha[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # password=... or password: ...
    (re.compile(r"(?i)\b(password[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # dek=... or dek: ... (Data Encryption Key)
    (re.compile(r"(?i)\b(dek[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # kek=... or kek: ... (Key Encryption Key)
    (re.compile(r"(?i)\b(kek[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # master_password=... or master_password: ...
    (re.compile(r"(?i)\b(master_password[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
    # master_key=... or master_key: ...
    (re.compile(r"(?i)\b(master_key[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]+([\"']?)"), r"\1[REDACTED]\2"),
]


def mask_sensitive(text: str) -> str:
    """Mask sensitive tokens, keys, and pins from a string."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    for pattern, replacement in SENSITIVE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class SensitiveMaskFilter(logging.Filter):
    """Logging filter that redacts secrets from record messages and args."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_sensitive(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (mask_sensitive(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    mask_sensitive(v) if isinstance(v, str) else v
                    for v in record.args
                )
        return True


class MaskingFormatter(logging.Formatter):
    """Formatter that masks secrets in formatted messages and tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return mask_sensitive(formatted)


# ── Exception Hooks ──────────────────────────────────────────────────────────

_logger = logging.getLogger("jarvis")


def handle_sys_exception(exc_type, exc_value, exc_traceback):
    """Global sys.excepthook to log unhandled exceptions."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    _logger.critical(
        "Uncaught system exception",
        exc_info=(exc_type, exc_value, exc_traceback),
    )


def handle_threading_exception(args: threading.ExceptHookArgs):
    """Global threading.excepthook to log thread crashes."""
    if issubclass(args.exc_type, KeyboardInterrupt):
        return
    thread_name = args.thread.name if args.thread else "unknown_thread"
    _logger.critical(
        f"Uncaught thread exception in {thread_name}",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


def handle_asyncio_exception(loop: asyncio.AbstractEventLoop, context: dict):
    """Asyncio loop exception handler."""
    msg = context.get("message", "Unhandled asyncio exception")
    exc = context.get("exception")
    if exc:
        _logger.critical(f"Asyncio exception: {msg}", exc_info=exc)
    else:
        _logger.critical(f"Asyncio exception: {msg} (context: {context})")


def install_asyncio_exception_handler(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Attach the unhandled exception handler to an event loop."""
    try:
        current_loop = loop or asyncio.get_event_loop()
        current_loop.set_exception_handler(handle_asyncio_exception)
    except Exception:
        pass


def install_global_hooks() -> None:
    """Install sys and threading exception hooks."""
    sys.excepthook = handle_sys_exception
    threading.excepthook = handle_threading_exception


# ── Logger Setup ─────────────────────────────────────────────────────────────

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def get_logger(name: str = "jarvis") -> logging.Logger:
    """Retrieve the application logger."""
    return logging.getLogger(name)


def setup_logger(
    log_dir: Optional[Path | str] = None,
    log_level: int = logging.INFO,
    install_hooks: bool = True,
) -> logging.Logger:
    """Configure the central logger with RotatingFileHandler and masking.

    - 5 files of 1 MB in <log_dir>/jarvis.log.
    - Safe with sys.stdout None (pythonw).
    - Secret redaction enabled on file and console handlers.
    """
    logger = logging.getLogger("jarvis")
    logger.setLevel(log_level)

    # Clear existing handlers to prevent duplicates if called again
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    # Resolve logs directory
    if log_dir is None:
        target_dir = get_base_dir() / "logs"
    else:
        target_dir = Path(log_dir)

    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "jarvis.log"

    mask_filter = SensitiveMaskFilter()
    formatter = MaskingFormatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # RotatingFileHandler: 5 files of 1 MB (1_000_000 bytes)
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(mask_filter)
    logger.addHandler(file_handler)

    # Console handler: only if sys.stdout is available (not None, not closed)
    if sys.stdout is not None:
        try:
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setLevel(log_level)
            console_handler.setFormatter(formatter)
            console_handler.addFilter(mask_filter)
            logger.addHandler(console_handler)
        except Exception:
            pass

    if install_hooks:
        install_global_hooks()

    logger.propagate = False
    return logger
