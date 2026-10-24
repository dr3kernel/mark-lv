"""
core/diagnostics.py — Lightweight process health diagnostics and queue telemetry.

Logs CPU/RAM usage, browser_control open pages count, and stop_detector audio queue metrics
periodically (every 30s) and on each stop command to jarvis.log without any private content.
Warns if queue backlogs or RAM usage exceeds safety thresholds.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Optional, Callable
import psutil

from core.logger import get_logger

logger = get_logger("jarvis")

_stop_detector_ref = None
_running = False
_monitor_thread: Optional[threading.Thread] = None

# Alert thresholds
QUEUE_WARN_THRESHOLD = 5
RAM_WARN_MB_THRESHOLD = 1500.0


def set_stop_detector_reference(detector) -> None:
    """Store reference to active LocalStopDetector for queue telemetry."""
    global _stop_detector_ref
    _stop_detector_ref = detector


def get_browser_pages_count() -> int:
    """Safely count active pages across managed browser sessions."""
    try:
        from actions import browser_control
        if hasattr(browser_control, "get_open_pages_count"):
            return browser_control.get_open_pages_count()
        # Fallback inspection if registry is accessible
        registry = getattr(browser_control, "_registry", None)
        if not registry:
            return 0
        count = 0
        with getattr(registry, "_lock", threading.Lock()):
            sessions = list(getattr(registry, "_sessions", {}).values())
        for sess in sessions:
            ctx = getattr(sess, "_context", None)
            if ctx and hasattr(ctx, "pages"):
                count += len(ctx.pages)
        return count
    except Exception:
        return 0


def log_diagnostics(reason: str = "periodic") -> dict:
    """Collect process metrics and write sanitized diagnostic log entry."""
    try:
        proc = psutil.Process(os.getpid())
        ram_mb = proc.memory_info().rss / (1024 * 1024)
        cpu_pct = proc.cpu_percent(interval=None)
    except Exception:
        ram_mb = 0.0
        cpu_pct = 0.0

    open_pages = get_browser_pages_count()

    queue_size = 0
    buffer_sec = 0.0
    if _stop_detector_ref is not None:
        try:
            if hasattr(_stop_detector_ref, "check_and_recover"):
                _stop_detector_ref.check_and_recover()
            q = getattr(_stop_detector_ref, "_queue", None)
            if q is not None:
                queue_size = q.qsize()
            total_samples = getattr(_stop_detector_ref, "_total_samples", 0)
            sample_rate = getattr(_stop_detector_ref, "SAMPLE_RATE", 16000)
            buffer_sec = round(total_samples / max(sample_rate, 1), 2)
        except Exception:
            pass

    metrics = {
        "reason": reason,
        "ram_mb": round(ram_mb, 1),
        "cpu_percent": round(cpu_pct, 1),
        "open_pages": open_pages,
        "stop_queue_size": queue_size,
        "stop_buffer_sec": buffer_sec,
    }

    # Standard clean diagnostic entry (zero private data)
    logger.info(
        f"[DIAGNOSTICS] RAM={metrics['ram_mb']}MB, CPU={metrics['cpu_percent']}%, "
        f"BrowserPages={metrics['open_pages']}, StopQueue={metrics['stop_queue_size']}, "
        f"StopBuffer={metrics['stop_buffer_sec']}s | trigger={reason}"
    )

    # Threshold alerts
    if queue_size >= QUEUE_WARN_THRESHOLD:
        logger.warning(
            f"[DIAGNOSTICS_WARNING] Stop detector queue accumulating: {queue_size} items "
            f"(threshold={QUEUE_WARN_THRESHOLD})"
        )
    if ram_mb >= RAM_WARN_MB_THRESHOLD:
        logger.warning(
            f"[DIAGNOSTICS_WARNING] Process RAM elevated: {ram_mb:.1f}MB "
            f"(threshold={RAM_WARN_MB_THRESHOLD}MB)"
        )

    return metrics


def _diagnostics_loop() -> None:
    while _running:
        time.sleep(30.0)
        if not _running:
            break
        try:
            log_diagnostics(reason="periodic_30s")
        except Exception:
            pass


def start_diagnostics_monitor(stop_detector=None) -> None:
    """Start 30-second background diagnostic reporter thread."""
    global _running, _monitor_thread
    if stop_detector is not None:
        set_stop_detector_reference(stop_detector)
    if _running:
        return
    _running = True
    _monitor_thread = threading.Thread(
        target=_diagnostics_loop,
        name="DiagnosticsMonitorThread",
        daemon=True,
    )
    _monitor_thread.start()


def stop_diagnostics_monitor() -> None:
    """Stop the diagnostic monitor thread."""
    global _running, _monitor_thread
    _running = False
    _monitor_thread = None
