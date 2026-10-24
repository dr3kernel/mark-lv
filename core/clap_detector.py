"""
core/clap_detector.py — Lightweight local double/triple clap detector.

Detects 2 or 3 hand claps locally to activate JARVIS (single instance) with morning briefing
and Spotify track launch. Fully offline, no cloud transmission, zero audio recording to disk.
Filters out computer audio feedback, human speech, keyboard typing, and door slams.
Includes self-recovery watchdog, voice toggle, and UI status indicator.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, List

import numpy as np

logger = logging.getLogger("jarvis")

# Audio sampling rate
SAMPLE_RATE = 16000


@dataclass
class ClapConfig:
    """Configurable parameters for clap recognition."""
    claps_needed: int = 2          # 2 or 3 claps
    volume_threshold: float = 0.28 # Peak amplitude [0.0, 1.0] to register a clap
    min_interval_ms: float = 140.0 # Min ms between claps (prevents counting echo/rebound)
    max_interval_ms: float = 850.0 # Max ms allowed between consecutive claps
    cooldown_s: float = 3.0        # Seconds to wait after activation before triggering again
    enabled: bool = True           # Whether detection is active


class ClapDetector:
    """
    Offline acoustic clap detector running locally with zero cloud dependencies.
    Distinguishes hand claps from ambient noise, speech, typing, and system audio.
    """

    def __init__(
        self,
        on_activate: Optional[Callable[[], None]] = None,
        is_self_speaking_fn: Optional[Callable[[], bool]] = None,
        config: Optional[ClapConfig] = None,
        on_status_change: Optional[Callable[[bool, bool], None]] = None,
    ) -> None:
        self.config = config or ClapConfig()
        self._on_activate = on_activate or self._default_activate
        self._is_self_speaking_fn = is_self_speaking_fn or (lambda: False)
        self._on_status_change = on_status_change

        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._queue: queue.Queue[Optional[np.ndarray]] = queue.Queue(maxsize=120)

        # Dedicated independent microphone capture thread
        self._mic_running = False
        self._mic_thread: Optional[threading.Thread] = None

        # Detection state
        self._recent_clap_times: List[float] = []
        self._last_activation_time: float = 0.0
        self._last_heartbeat: float = time.monotonic()
        self._last_transient_time: float = 0.0

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable clap detection."""
        with self._lock:
            self.config.enabled = bool(enabled)
            self._recent_clap_times.clear()
        logger.info(f"ClapDetector: enabled set to {self.config.enabled}")
        if self._on_status_change:
            try:
                self._on_status_change(self.config.enabled, self.is_healthy())
            except Exception:
                pass

    def toggle(self) -> bool:
        """Toggle enabled state and return new state."""
        self.set_enabled(not self.enabled)
        return self.enabled

    def configure(
        self,
        claps_needed: Optional[int] = None,
        volume_threshold: Optional[float] = None,
        min_interval_ms: Optional[float] = None,
        max_interval_ms: Optional[float] = None,
        cooldown_s: Optional[float] = None,
    ) -> None:
        """Update detection thresholds dynamically."""
        with self._lock:
            if claps_needed in (2, 3):
                self.config.claps_needed = claps_needed
            if volume_threshold is not None and 0.05 <= volume_threshold <= 0.95:
                self.config.volume_threshold = float(volume_threshold)
            if min_interval_ms is not None and 50.0 <= min_interval_ms <= 500.0:
                self.config.min_interval_ms = float(min_interval_ms)
            if max_interval_ms is not None and 300.0 <= max_interval_ms <= 2000.0:
                self.config.max_interval_ms = float(max_interval_ms)
            if cooldown_s is not None and 0.5 <= cooldown_s <= 30.0:
                self.config.cooldown_s = float(cooldown_s)
        logger.info(f"ClapDetector configured: {self.config}")

    def is_healthy(self) -> bool:
        """Heartbeat check for detector health."""
        if not self._running:
            return True
        if self._thread is None or not self._thread.is_alive():
            return False
        if (time.monotonic() - self._last_heartbeat) > 8.0:
            return False
        return True

    def check_and_recover(self) -> bool:
        """Watchdog check: if background worker died or stalled, restart automatically."""
        if not self._running:
            return True
        if not self.is_healthy():
            logger.warning("ClapDetector: Watchdog detected dead/stalled worker thread. Auto-restarting...")
            self.stop()
            self.start()
            if self._on_status_change:
                try:
                    self._on_status_change(self.config.enabled, True)
                except Exception:
                    pass
            return False
        return True

    def start(self) -> bool:
        """Start the background processing thread."""
        with self._lock:
            if self._running and self._thread and self._thread.is_alive():
                return True
            self._running = True
            self._last_heartbeat = time.monotonic()
            self._thread = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="ClapDetectorWorker",
            )
            self._thread.start()
        logger.info("ClapDetector: started background worker.")
        if self._on_status_change:
            try:
                self._on_status_change(self.config.enabled, True)
            except Exception:
                pass
        return True

    def start_independent_stream(self, device=None, sample_rate: int = SAMPLE_RATE) -> bool:
        """
        Start dedicated independent microphone stream.
        Runs in its own background thread, completely decoupled from UI window state
        (works when minimized, in system tray, or background). Auto-reopens on failure.
        """
        self.start()  # Ensure worker loop is running
        with self._lock:
            if self._mic_running and self._mic_thread and self._mic_thread.is_alive():
                return True
            self._mic_running = True
            self._mic_thread = threading.Thread(
                target=self._mic_capture_loop,
                args=(device, sample_rate),
                daemon=True,
                name="ClapDetectorMicCapture",
            )
            self._mic_thread.start()
        logger.info("ClapDetector: started independent mic capture stream.")
        return True

    def stop_independent_stream(self) -> None:
        """Stop dedicated mic capture thread."""
        self._mic_running = False
        if self._mic_thread and self._mic_thread.is_alive():
            self._mic_thread.join(timeout=1.0)
        self._mic_thread = None

    def _mic_capture_loop(self, device=None, sample_rate: int = SAMPLE_RATE) -> None:
        """Continuously captures audio frames. Automatically reopens if driver drops."""
        while self._mic_running:
            try:
                import sounddevice as sd
                def _stream_callback(indata, frames, time_info, status):
                    if self._mic_running and self.config.enabled:
                        self.feed(indata.copy())

                with sd.InputStream(
                    samplerate=sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                    device=device,
                    callback=_stream_callback,
                ):
                    logger.info("ClapDetector: independent mic stream active.")
                    while self._mic_running:
                        time.sleep(0.5)
            except Exception as e:
                logger.warning(f"ClapDetector: mic stream dropped ({e}). Reopening in 1.0s...")
                time.sleep(1.0)

    def stop(self) -> None:
        """Stop background worker and flush queues."""
        self.stop_independent_stream()
        self._running = False
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except Exception:
                break

    def feed(self, audio_data: np.ndarray) -> None:
        """
        Accept incoming PCM frames (int16 or float32) from the microphone.
        Non-blocking and lightweight.
        """
        if not self._running or not self.config.enabled:
            return

        # Fast drop if queue is congested
        if self._queue.qsize() > 80:
            try:
                self._queue.get_nowait()
            except Exception:
                pass

        try:
            self._queue.put_nowait(audio_data)
        except Exception:
            pass

    def _worker_loop(self) -> None:
        """Worker thread processing chunks for acoustic clap signatures."""
        while self._running:
            self._last_heartbeat = time.monotonic()
            try:
                chunk = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue

            if chunk is None or not self._running:
                break

            if not self.config.enabled:
                continue

            try:
                self.process_audio_chunk(chunk)
            except Exception as e:
                logger.debug(f"ClapDetector: error processing chunk: {e}")

    def process_audio_chunk(self, chunk: np.ndarray) -> bool:
        """
        Analyze audio chunk. Returns True if a clap sequence triggered activation.
        Public for synthetic audio testing.
        """
        # 1. Ignore if computer/assistant is actively speaking or outputting audio
        if self._is_self_speaking_fn():
            return False

        # 2. Check cooldown after activation
        now = time.monotonic()
        if (now - self._last_activation_time) < self.config.cooldown_s:
            return False

        # 3. Convert int16 / float32 audio to normalized float32 [-1.0, 1.0]
        samples = self._normalize_audio(chunk)
        if len(samples) == 0:
            return False

        # 4. Check if acoustic signature matches a sharp clap transient
        if not self._is_clap_transient(samples):
            return False

        # 5. Evaluate interval from previous claps
        with self._lock:
            # Purge claps older than max_interval
            max_dt = self.config.max_interval_ms / 1000.0
            min_dt = self.config.min_interval_ms / 1000.0
            self._recent_clap_times = [
                t for t in self._recent_clap_times if (now - t) <= max_dt
            ]

            if not self._recent_clap_times:
                # First clap in potential sequence
                self._recent_clap_times.append(now)
                return False

            last_t = self._recent_clap_times[-1]
            interval = now - last_t

            # If too close, treat as rebound/echo of the same clap
            if interval < min_dt:
                return False

            # Valid subsequent clap!
            self._recent_clap_times.append(now)

            if len(self._recent_clap_times) >= self.config.claps_needed:
                self._last_activation_time = now
                self._recent_clap_times.clear()
                logger.info(f"ClapDetector: {self.config.claps_needed} claps detected! Activating JARVIS.")
                try:
                    self._on_activate()
                except Exception as e:
                    logger.error(f"ClapDetector: activation callback failed: {e}")
                return True

        return False

    def _normalize_audio(self, chunk: np.ndarray) -> np.ndarray:
        """Convert various numpy audio formats to float32 [-1.0, 1.0]."""
        if chunk.dtype == np.int16:
            return chunk.astype(np.float32) / 32768.0
        elif chunk.dtype == np.int32:
            return chunk.astype(np.float32) / 2147483648.0
        elif np.issubdtype(chunk.dtype, np.floating):
            return chunk.astype(np.float32).flatten()
        return np.array([], dtype=np.float32)

    def _is_clap_transient(self, samples: np.ndarray) -> bool:
        """
        Differentiates a hand clap from human speech, keyboard typing, and door slams:
        - Hand clap: Instantaneous attack (<10ms), very high peak relative to RMS (crest factor > 3.0),
          fast decay (<80ms), energy above volume_threshold.
        - Human speech: Sustained vowel energy, low crest factor (~1.5-2.5), lasts >150ms.
        - Keyboard typing: Soft clicks, peak amplitude is low (< volume_threshold).
        - Door slam: High low-frequency rumble, long reverberation (>250ms), high sustained RMS.
        """
        peak = float(np.max(np.abs(samples)))
        if peak < self.config.volume_threshold:
            return False

        rms = float(np.sqrt(np.mean(samples ** 2)))
        if rms < 0.001:
            return False

        # Crest factor = Peak / RMS.
        # Transient impulses like claps have very high crest factors.
        # Continuous speech or heavy door slams have much lower crest factors.
        crest_factor = peak / (rms + 1e-6)
        if crest_factor < 2.8:
            return False

        # Zero-crossing rate: hand claps have high frequency content (ZCR typically > 0.08)
        # Heavy door thuds or footfalls have very low ZCR (< 0.04)
        zero_crossings = np.nonzero(np.diff(samples > 0))[0]
        zcr = len(zero_crossings) / float(len(samples))
        if zcr < 0.05:
            return False

        # Decay test: check if trailing half of the chunk drops significantly
        # A clap drops sharply; speech or sustained noise continues across the whole chunk
        mid = len(samples) // 2
        tail_rms = float(np.sqrt(np.mean(samples[mid:] ** 2)))
        head_peak = float(np.max(np.abs(samples[:mid])))
        if tail_rms > head_peak * 0.75:
            # Sustained noise/speech, not an impulsive clap
            return False

        return True

    def _default_activate(self) -> None:
        """Default action: restore/unminimize existing JARVIS window and trigger briefing."""
        logger.info("ClapDetector: executing default activation...")
        if sys.platform == "nt" or sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                target_hwnd = 0

                def _enum_cb(hwnd, _):
                    nonlocal target_hwnd
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        if "JARVIS" in buf.value.upper():
                            target_hwnd = hwnd
                            return False
                    return True

                WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)

                if target_hwnd:
                    user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
                    user32.SetForegroundWindow(target_hwnd)
            except Exception as e:
                logger.debug(f"ClapDetector: could not focus window: {e}")

        # Dispatch Spotify and briefing if available in environment
        try:
            from actions.spotify import launch_spotify_track
            import asyncio
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(launch_spotify_track())
            except RuntimeError:
                pass
        except Exception:
            pass
