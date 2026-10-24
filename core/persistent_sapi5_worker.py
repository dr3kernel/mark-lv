"""
core/persistent_sapi5_worker.py — Persistent SAPI5 Speech Worker for Low-Latency Offline Voice Synthesis.

Maintains a dedicated daemon thread with an initialized COM apartment and persistent SpVoice instance,
eliminating the ~158ms overhead of pythoncom.CoInitialize() and Dispatch("SAPI.SpVoice") per speech turn.
Provides instant (<0.5ms) non-blocking dispatch and instantaneous barge-in abort via SVSFPurgeBeforeSpeak.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger("jarvis")

# SAPI SpeechVoiceSpeakFlags constants
SVSF_DEFAULT: int = 0
SVS_FLAGS_ASYNC: int = 1
SVSF_PURGE_BEFORE_SPEAK: int = 2


@dataclass
class _SpeakTask:
    text: str
    completion_event: Optional[threading.Event]
    purge_first: bool
    created_at: float


class PersistentSAPI5Worker:
    """
    Dedicated worker thread maintaining a persistent SAPI5 SpVoice COM instance.
    Receives speak and abort commands via a thread-safe queue.
    """

    def __init__(self, preferred_lang: str = "pt", auto_start: bool = True) -> None:
        self.preferred_lang = preferred_lang.lower()
        self._queue: queue.Queue[Any] = queue.Queue()
        self._stop_event = threading.Event()
        self._abort_event = threading.Event()
        self._ready_event = threading.Event()
        self._lock = threading.Lock()

        self._thread: Optional[threading.Thread] = None
        self._is_ready: bool = False
        self._is_speaking: bool = False
        self._active_voice_name: Optional[str] = None

        # Telemetry metrics
        self._total_speeches: int = 0
        self._total_aborts: int = 0
        self._total_dispatch_time_ms: float = 0.0

        if auto_start and sys.platform == "win32":
            self.start()

    @property
    def is_ready(self) -> bool:
        """True when the worker thread is running and the COM SpVoice instance is initialized."""
        return self._is_ready and self._thread is not None and self._thread.is_alive()

    @property
    def is_speaking(self) -> bool:
        """True while SAPI5 is actively playing acoustic speech."""
        return self._is_speaking

    @property
    def active_voice_name(self) -> Optional[str]:
        return self._active_voice_name

    def start(self, wait_timeout: float = 2.0) -> bool:
        """Starts the persistent background worker thread and initializes COM."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._is_ready

            self._stop_event.clear()
            self._abort_event.clear()
            self._ready_event.clear()

            self._thread = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="PersistentSAPI5Worker",
            )
            self._thread.start()

        # Wait briefly for worker initialization
        if wait_timeout > 0:
            self._ready_event.wait(timeout=wait_timeout)
        return self._is_ready

    def _worker_loop(self) -> None:
        """Main loop of the dedicated COM worker thread."""
        speaker = None
        pythoncom_module = None

        if sys.platform == "win32":
            try:
                import pythoncom
                import win32com.client
                pythoncom_module = pythoncom
                pythoncom_module.CoInitialize()

                speaker = win32com.client.Dispatch("SAPI.SpVoice")

                # Configure preferred voice if available (e.g. Portuguese Brazil)
                try:
                    voices = speaker.GetVoices()
                    target_voice = None
                    for i in range(voices.Count):
                        v = voices.Item(i)
                        desc = v.GetDescription().lower()
                        if "portuguese" in desc or "brazil" in desc or "maria" in desc:
                            target_voice = v
                            break
                    if target_voice is not None:
                        speaker.Voice = target_voice
                        self._active_voice_name = target_voice.GetDescription()
                    else:
                        self._active_voice_name = speaker.Voice.GetDescription()
                    del voices
                except Exception as ve:
                    logger.debug(f"[SAPI5Worker] Voice selection notice: {ve}")

                self._is_ready = True
                logger.info(f"[SAPI5Worker] Persistent SAPI5 initialized successfully. Voice: {self._active_voice_name}")
            except Exception as e:
                logger.warning(f"[SAPI5Worker] SAPI5 COM initialization failed: {e}")
                self._is_ready = False
        else:
            logger.info("[SAPI5Worker] Non-Windows platform; persistent SAPI5 worker disabled.")
            self._is_ready = False

        self._ready_event.set()

        try:
            while not self._stop_event.is_set():
                try:
                    item = self._queue.get(timeout=0.05)
                except queue.Empty:
                    continue

                if item is None or item == "SHUTDOWN":
                    break

                if item == "ABORT":
                    if speaker is not None:
                        try:
                            speaker.Speak("", SVSF_PURGE_BEFORE_SPEAK)
                        except Exception:
                            pass
                    continue

                if isinstance(item, _SpeakTask):
                    # If abort occurred before taking item from queue, discard immediately
                    if self._abort_event.is_set():
                        if item.completion_event is not None:
                            item.completion_event.set()
                        continue

                    self._is_speaking = True
                    try:
                        if speaker is not None:
                            flags = SVS_FLAGS_ASYNC
                            if item.purge_first:
                                flags |= SVSF_PURGE_BEFORE_SPEAK

                            speaker.Speak(item.text, flags)

                            # Poll in fast slices (30ms) to allow instantaneous abort
                            while not self._stop_event.is_set() and not self._abort_event.is_set():
                                try:
                                    if speaker.WaitUntilDone(30):
                                        break
                                except Exception:
                                    break

                            if self._abort_event.is_set():
                                try:
                                    speaker.Speak("", SVSF_PURGE_BEFORE_SPEAK)
                                except Exception:
                                    pass
                        else:
                            # Fallback logging if speaker not available
                            logger.info(f"[OfflineSpokenFallback]: {item.text}")
                    except Exception as speak_err:
                        logger.debug(f"[SAPI5Worker] Speech execution error: {speak_err}")
                    finally:
                        self._is_speaking = False
                        if item.completion_event is not None:
                            item.completion_event.set()
        finally:
            # Clean teardown
            self._is_speaking = False
            self._is_ready = False

            # Drain any remaining tasks in queue so waiting callers don't hang
            while not self._queue.empty():
                try:
                    q_item = self._queue.get_nowait()
                    if isinstance(q_item, _SpeakTask) and q_item.completion_event:
                        q_item.completion_event.set()
                except Exception:
                    break

            if speaker is not None:
                try:
                    speaker.Speak("", SVSF_PURGE_BEFORE_SPEAK)
                except Exception:
                    pass
                del speaker

            if pythoncom_module is not None:
                try:
                    pythoncom_module.CoUninitialize()
                except Exception:
                    pass
            logger.info("[SAPI5Worker] Persistent SAPI5 worker terminated cleanly.")

    def speak(
        self,
        text: str,
        blocking: bool = False,
        purge_first: bool = False,
        timeout: Optional[float] = 30.0,
    ) -> bool:
        """
        Enqueues text for spoken synthesis.
        - If blocking=False: returns immediately (<0.2ms dispatch).
        - If blocking=True: blocks until speech output completes or timeout expires.
        Returns True if successfully enqueued/dispatched, False if worker is unavailable.
        """
        if not text or not text.strip():
            return False

        if not self.is_ready:
            return False

        t0 = time.perf_counter()

        # Clear any prior abort flag for this new explicit speech request
        self._abort_event.clear()

        completion_ev = threading.Event() if blocking else None
        task = _SpeakTask(
            text=text.strip(),
            completion_event=completion_ev,
            purge_first=purge_first,
            created_at=t0,
        )

        try:
            self._queue.put(task)
            self._total_speeches += 1
            dispatch_ms = (time.perf_counter() - t0) * 1000.0
            self._total_dispatch_time_ms += dispatch_ms
        except Exception as e:
            logger.debug(f"[SAPI5Worker] Queue put error: {e}")
            return False

        if blocking and completion_ev is not None:
            return completion_ev.wait(timeout=timeout)

        return True

    def abort(self) -> None:
        """
        Immediately silences any active speech in <30ms and discards all pending queued speech.
        Thread-safe and suitable for barge-in and emergency stop triggers.
        """
        self._abort_event.set()
        self._is_speaking = False
        self._total_aborts += 1

        # Drain pending speech tasks
        drained_count = 0
        while not self._queue.empty():
            try:
                item = self._queue.get_nowait()
                if isinstance(item, _SpeakTask):
                    drained_count += 1
                    if item.completion_event is not None:
                        item.completion_event.set()
            except queue.Empty:
                break

        # Wake worker loop to issue SVSFPurgeBeforeSpeak
        try:
            self._queue.put("ABORT")
        except Exception:
            pass

        if drained_count > 0:
            logger.debug(f"[SAPI5Worker] Abort purged {drained_count} queued speech tasks.")

    def stop(self, timeout: float = 2.0) -> None:
        """Signals the worker thread to stop and waits for clean uninitialization."""
        self._stop_event.set()
        self.abort()

        try:
            self._queue.put("SHUTDOWN")
        except Exception:
            pass

        with self._lock:
            th = self._thread
            self._thread = None

        if th is not None and th.is_alive():
            th.join(timeout=timeout)

    def get_metrics(self) -> dict[str, Any]:
        """Returns operational metrics and telemetry."""
        avg_dispatch = (
            (self._total_dispatch_time_ms / self._total_speeches)
            if self._total_speeches > 0
            else 0.0
        )
        return {
            "is_ready": self.is_ready,
            "is_speaking": self.is_speaking,
            "active_voice_name": self._active_voice_name,
            "total_speeches": self._total_speeches,
            "total_aborts": self._total_aborts,
            "avg_dispatch_ms": round(avg_dispatch, 3),
            "queue_depth": self._queue.qsize(),
        }


# ─────────────────────────────────────────────────────────────────────────────
# Global Singleton Worker Management
# ─────────────────────────────────────────────────────────────────────────────

_GLOBAL_SAPI5_WORKER: Optional[PersistentSAPI5Worker] = None
_WORKER_INIT_LOCK = threading.Lock()


def get_sapi5_worker() -> Optional[PersistentSAPI5Worker]:
    """Returns the current global PersistentSAPI5Worker instance if active."""
    return _GLOBAL_SAPI5_WORKER


def start_sapi5_worker(auto_create: bool = True) -> Optional[PersistentSAPI5Worker]:
    """Starts or returns the global singleton PersistentSAPI5Worker."""
    global _GLOBAL_SAPI5_WORKER
    with _WORKER_INIT_LOCK:
        if _GLOBAL_SAPI5_WORKER is not None and _GLOBAL_SAPI5_WORKER.is_ready:
            return _GLOBAL_SAPI5_WORKER

        if auto_create and sys.platform == "win32":
            try:
                worker = PersistentSAPI5Worker(auto_start=True)
                if worker.is_ready:
                    _GLOBAL_SAPI5_WORKER = worker
                    return _GLOBAL_SAPI5_WORKER
            except Exception as e:
                logger.debug(f"[SAPI5Worker] Global singleton start error: {e}")
        return None


def stop_sapi5_worker() -> None:
    """Stops and clears the global singleton PersistentSAPI5Worker."""
    global _GLOBAL_SAPI5_WORKER
    with _WORKER_INIT_LOCK:
        if _GLOBAL_SAPI5_WORKER is not None:
            try:
                _GLOBAL_SAPI5_WORKER.stop()
            except Exception:
                pass
            _GLOBAL_SAPI5_WORKER = None
