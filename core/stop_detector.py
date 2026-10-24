"""
core/stop_detector.py — Lightweight local stop-word detector for real-time speech interruption.

Listens continuously for immediate voice cancel commands ("pare", "jarvis pare", "para", "chega", "cala a boca")
even while the assistant is actively speaking through the speakers.
Runs in a background thread with zero cloud dependency and prevents false self-triggering from assistant echo.
"""

from __future__ import annotations

import os
import queue
import re
import threading
import time
from typing import Callable, Optional
import numpy as np

from core import task_manager
from core.logger import get_logger

logger = get_logger("jarvis")

# Audio sampling rate expected from the microphone
SAMPLE_RATE = 16000

# Minimum RMS level to treat a slice as potential human speech rather than silence
_MIN_SPEECH_RMS = 0.02

# Duration of rolling audio buffer for local stop detection (~1.8 seconds to capture compound imperative phrases)
_BUFFER_SAMPLES = int(SAMPLE_RATE * 1.8)


class LocalStopDetector:
    """Local, offline keyword detector that interrupts speech and halts active tasks."""

    def __init__(
        self,
        on_stop: Callable[[str], None],
        is_self_speaking_fn: Optional[Callable[[], tuple[bool, str]]] = None,
        model_name: str = "tiny",
    ) -> None:
        self._on_stop = on_stop
        self._is_self_speaking_fn = is_self_speaking_fn or (lambda: (False, ""))
        self._model_name = model_name
        self._queue: queue.Queue[Optional[tuple[float, np.ndarray]]] = queue.Queue(maxsize=100)
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._model = None
        self._ready = False
        self._warmup_event = threading.Event()
        self._lock = threading.Lock()
        self._audio_buffer: list[tuple[float, np.ndarray]] = []
        self._total_samples = 0
        self._last_trigger_time = 0.0
        self._last_heartbeat = time.monotonic()
        self.last_latency_ms = 0.0
        self.last_infer_ms = 0.0
        self.last_abort_ms = 0.0

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def warmup_event(self) -> threading.Event:
        """Event signaled when LocalStopDetector completes initialization/warmup (success or failure)."""
        return self._warmup_event

    def wait_warmup(self, timeout: Optional[float] = None) -> bool:
        """Wait until initialization and warmup pass have completed."""
        return self._warmup_event.wait(timeout=timeout)

    @property
    def voice_stop_active(self) -> bool:
        return self.is_healthy()

    def heartbeat(self) -> float:
        return self._last_heartbeat

    def is_healthy(self) -> bool:
        if not self._running:
            return False
        if self._thread is None or not self._thread.is_alive():
            return False
        # If no heartbeat within 8.0s while running, consider worker stalled
        if (time.monotonic() - self._last_heartbeat) > 8.0:
            return False
        return True

    def check_and_recover(self, ui_notify: Optional[Callable[[bool, str], None]] = None) -> bool:
        """Watchdog check: if worker died or stalled, restart automatically and notify."""
        if not self._running:
            return True
        if not self.is_healthy():
            logger.warning("LocalStopDetector: Watchdog detected dead/stalled worker thread. Auto-restarting...")
            print("[JARVIS] ⚠️ LocalStopDetector worker dead or frozen. Auto-restarting...")
            if ui_notify:
                try:
                    ui_notify(False, "Parada por voz inativa (reiniciando)")
                except Exception:
                    pass
            self._thread = None
            self._running = False
            self.start()
            if ui_notify:
                try:
                    ui_notify(True, "Parada por voz ativa")
                except Exception:
                    pass
            return False
        return True

    def start(self) -> bool:
        """Start the background inference worker."""
        if self._running and self._thread and self._thread.is_alive():
            return True
        self._running = True
        self._last_heartbeat = time.monotonic()
        self._thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="LocalStopDetectorThread",
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop worker and release resources."""
        self._running = False
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._ready = False
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except Exception:
                break

    def feed(self, frame_int16: np.ndarray) -> None:
        """Feed a block of 16-bit PCM samples from the microphone callback.
        Must remain lightweight and non-blocking. Drops stale frames if queue backs up
        to guarantee response latency under 1 second.
        """
        if not self._running:
            return
        try:
            now = time.monotonic()
            # Flatten to 1-D if multi-channel/2-D mono
            if getattr(frame_int16, "ndim", 1) > 1:
                data = frame_int16[:, 0].astype(np.float32) / 32768.0
            else:
                data = frame_int16.astype(np.float32) / 32768.0

            # Bounded queue: if backlog exceeds 8 frames, drop oldest frame to ensure latency < 1s
            if self._queue.qsize() > 8:
                try:
                    self._queue.get_nowait()
                except Exception:
                    pass

            self._queue.put_nowait((now, data))
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait((now, data))
            except Exception:
                pass
        except Exception:
            pass

    def _init_model(self) -> bool:
        """Lazy initialization of faster-whisper model using local cache files only."""
        if self._model is not None:
            self._warmup_event.set()
            return True
        try:
            from faster_whisper import WhisperModel
            cpu_threads = min(4, os.cpu_count() or 4)
            self._model = WhisperModel(
                self._model_name,
                device="cpu",
                compute_type="int8",
                cpu_threads=cpu_threads,
                local_files_only=True,
            )
            # Warm-up inference so first forward pass is instantaneous
            try:
                dummy = np.zeros(1600, dtype=np.float32)
                list(self._model.transcribe(dummy, language="pt", beam_size=1)[0])
            except Exception:
                pass
            self._ready = True
            logger.info(f"LocalStopDetector: Whisper '{self._model_name}' ready and warmed up on CPU ({cpu_threads} threads, local_files_only=True)")
            return True
        except Exception as e:
            logger.warning(f"LocalStopDetector: Could not load Whisper model: {e}")
            self._ready = False
            return False
        finally:
            self._warmup_event.set()

    def warmup(self) -> None:
        """Trigger early initialization and warm-up."""
        if self._model is None:
            self._init_model()

    def _worker_loop(self) -> None:
        # Initialize model in the worker thread
        self._init_model()

        while self._running:
            self._last_heartbeat = time.monotonic()
            try:
                item = self._queue.get(timeout=0.2)
                if item is None or not self._running:
                    break
            except queue.Empty:
                continue

            try:
                # Drain ALL pending frames immediately to prevent any queue backlog lag
                items = [item]
                while True:
                    try:
                        extra = self._queue.get_nowait()
                        if extra is None:
                            return
                        items.append(extra)
                    except queue.Empty:
                        break

                for entry in items:
                    if isinstance(entry, tuple):
                        ts, frame = entry
                    else:
                        ts, frame = time.monotonic(), entry
                    self._audio_buffer.append((ts, frame))
                    self._total_samples += len(frame)

                # Keep rolling window of ~_BUFFER_SAMPLES (approx 0.8s)
                while self._total_samples > _BUFFER_SAMPLES and len(self._audio_buffer) > 1:
                    removed_ts, removed_frame = self._audio_buffer.pop(0)
                    self._total_samples -= len(removed_frame)

                # Analyze if enough audio is accumulated (~0.4s)
                if self._total_samples >= int(SAMPLE_RATE * 0.4):
                    concat_audio = np.concatenate([f for _, f in self._audio_buffer])
                    rms = float(np.sqrt(np.mean(concat_audio * concat_audio)))

                    # Cooldown of 0.5s after a trigger to avoid repeated firing
                    now = time.monotonic()
                    if rms >= _MIN_SPEECH_RMS and (now - self._last_trigger_time) > 0.5:
                        latest_audio_ts = self._audio_buffer[-1][0] if self._audio_buffer else now
                        self._process_speech(concat_audio, latest_audio_ts=latest_audio_ts)
            except Exception as loop_err:
                logger.warning(f"LocalStopDetector: Error in worker iteration: {loop_err}")

    def _process_speech(self, audio_data: np.ndarray, latest_audio_ts: Optional[float] = None) -> None:
        if self._model is None:
            return

        t_infer_start = time.monotonic()
        if latest_audio_ts is None:
            latest_audio_ts = t_infer_start

        try:
            segments, _ = self._model.transcribe(
                audio_data,
                language="pt",
                beam_size=1,
                best_of=1,
                temperature=0.0,
                condition_on_previous_text=False,
                vad_filter=True,
            )
            text = " ".join(s.text for s in segments).strip()
            t_infer_end = time.monotonic()
            if not text:
                return

            # Check if this text is an intentional stop command
            if task_manager.is_cancel_voice_command(text):
                # Echo prevention: check if the assistant is currently speaking this exact word
                is_speaking, current_text = self._is_self_speaking_fn()
                if is_speaking and current_text:
                    clean_current = re.sub(r"[^\w\s]", " ", current_text.lower()).strip()
                    clean_recog = re.sub(r"[^\w\s]", " ", text.lower()).strip()
                    # If the assistant's own synthesized speech contains the word as a whole token, check if it's echo
                    if re.search(r"\b" + re.escape(clean_recog) + r"\b", clean_current):
                        # If clean_recog is 'para' and the assistant only used it prepositionally ('para você', 'para a', etc.),
                        # and is not currently voicing that word in its tail, it is NOT stop-word echo
                        if clean_recog in ("para", "pará"):
                            is_prep = bool(re.search(
                                r"\bpar[aá]\s+(a|o|as|os|um|uma|uns|umas|mim|voc[eê]|ti|ele|ela|n[oó]s|v[oó]s|eles|elas)\b",
                                clean_current
                            ))
                            current_words = clean_current.split()
                            tail = current_words[-2:] if current_words else []
                            if is_prep and clean_recog not in tail:
                                pass  # legitimate user stop command, do not suppress
                            else:
                                return
                        else:
                            return

                self._last_trigger_time = time.monotonic()

                # Clear audio buffer and queue immediately upon stop detection
                self._audio_buffer.clear()
                self._total_samples = 0
                while True:
                    try:
                        self._queue.get_nowait()
                    except queue.Empty:
                        break

                t_abort_start = time.monotonic()
                try:
                    self._on_stop(text)
                except Exception as e:
                    logger.error(f"LocalStopDetector: Error invoking on_stop callback: {e}")
                t_abort_end = time.monotonic()

                total_latency_ms = (t_abort_end - latest_audio_ts) * 1000.0
                infer_ms = (t_infer_end - t_infer_start) * 1000.0
                abort_ms = (t_abort_end - t_abort_start) * 1000.0
                self.last_latency_ms = total_latency_ms
                self.last_infer_ms = infer_ms
                self.last_abort_ms = abort_ms

                # Latency logging without private content (no transcribed words, no user PII)
                logger.info(
                    f"[STOP_LATENCY] Voice cancel abort completed | Total latency: {total_latency_ms:.1f}ms "
                    f"(inference: {infer_ms:.1f}ms, abort: {abort_ms:.1f}ms)"
                )
                print(f"[JARVIS] 🛑 Local stop detector caught cancel (latência total: {total_latency_ms:.0f}ms)")

        except Exception as e:
            # Never crash the worker thread
            pass
