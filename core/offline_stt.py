"""
core/offline_stt.py — Isolated Offline Speech-to-Text (STT) Engine for JARVIS Mark LV.

Design & Architectural Invariants:
1. Fully Offline & Local:
   - Uses faster-whisper with CTranslate2 INT8 quantization on CPU.
   - strictly enforces `local_files_only=True` to prevent automatic model downloads or network calls.
   - Zero cloud transmission, zero outbound sockets, zero external telemetry.
2. Lightweight & Lazy:
   - Importing this module NEVER loads heavy neural weights or allocates model RAM.
   - Explicit lifecycle management (`load_model()`, `unload_model()`, `is_ready()`).
   - Supports dependency injection (`model=...`) to allow fast, deterministic unit testing without weights.
3. Strict Audio Contract:
   - Expected input: 16,000 Hz, 1-channel (mono), 16-bit PCM (int16 bytes or ndarray) or normalized float32.
   - Automatic validation, dimension flattening, and float32 [-1.0, 1.0] scaling.
   - Instant silence short-circuit (<0.1 ms) avoiding unnecessary neural forward passes on empty audio.
4. Security & Safety Invariants:
   - Pure transcription engine: NEVER executes tools, shell commands, or operating system actions.
   - NEVER writes audio recordings, transcripts, or user PII to disk.
   - Error messages are sanitized and never leak sensitive buffer contents or stack paths.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Tuple, Union

import numpy as np

logger = logging.getLogger("jarvis")

# Standard audio contract for Whisper / speech models
STANDARD_SAMPLE_RATE = 16000
_MIN_AUDIO_SAMPLES = 160  # Minimum 10ms of audio
_MAX_AUDIO_SAMPLES = 16000 * 120  # Maximum 120s of audio per segment
_SILENCE_RMS_FLOOR = 0.001  # Audio below this RMS is considered complete silence


@dataclass
class TranscriptionResult:
    """Predictable return structure for offline STT transcription."""
    text: str
    language: str = "pt"
    duration_s: float = 0.0
    segments: List[dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0
    no_speech_prob: float = 0.0
    inference_time_ms: float = 0.0
    success: bool = True
    error: Optional[str] = None


def get_cached_models_dir() -> Path:
    """Return the local HuggingFace cache directory without creating or downloading files."""
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return Path(hf_home) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def list_local_whisper_models() -> List[str]:
    """
    Enumerate whisper models already downloaded and cached locally on disk.
    Does not attempt any network requests.
    """
    cache_dir = get_cached_models_dir()
    if not cache_dir.exists():
        return []

    available = []
    for model_dir in cache_dir.glob("models--Systran--faster-whisper-*"):
        snapshots_dir = model_dir / "snapshots"
        if snapshots_dir.exists():
            for snap in snapshots_dir.iterdir():
                if (snap / "model.bin").exists() and (snap / "config.json").exists():
                    # Extract model size name: e.g. 'models--Systran--faster-whisper-tiny' -> 'tiny'
                    size_name = model_dir.name.replace("models--Systran--faster-whisper-", "")
                    if size_name not in available:
                        available.append(size_name)
    return sorted(available)


def is_model_cached(model_size: str) -> bool:
    """Check if a specific model size (e.g. 'tiny', 'base') is cached locally."""
    clean_size = str(model_size).lower().strip()
    return clean_size in list_local_whisper_models()


def validate_and_prepare_audio(
    audio: Union[bytes, np.ndarray, None],
    sample_rate: int = STANDARD_SAMPLE_RATE,
) -> Tuple[bool, Optional[np.ndarray], float, Optional[str]]:
    """
    Validate input audio and convert to 1D float32 normalized [-1.0, 1.0].
    Returns: (is_valid: bool, prepared_audio: Optional[np.ndarray], rms: float, error_msg: Optional[str])
    """
    if audio is None:
        return False, None, 0.0, "Áudio vazio (None fornecido)"

    if sample_rate != STANDARD_SAMPLE_RATE:
        return False, None, 0.0, f"Taxa de amostragem inválida ({sample_rate} Hz). Esperado {STANDARD_SAMPLE_RATE} Hz"

    # 1. Type validation and conversion to ndarray
    if isinstance(audio, bytes):
        if len(audio) == 0:
            return False, None, 0.0, "Buffer de áudio vazio (0 bytes)"
        if len(audio) % 2 != 0:
            return False, None, 0.0, "Buffer PCM int16 inválido (tamanho ímpar em bytes)"
        raw_arr = np.frombuffer(audio, dtype=np.int16)
    elif isinstance(audio, np.ndarray):
        if audio.size == 0:
            return False, None, 0.0, "Array de áudio vazio (0 amostras)"
        raw_arr = audio
    else:
        return False, None, 0.0, f"Tipo de áudio não suportado: {type(audio).__name__}. Esperado bytes ou np.ndarray"

    # 2. Dimensionality flattening (mono conversion)
    if raw_arr.ndim > 1:
        # If multi-channel, pick channel 0
        raw_arr = raw_arr[:, 0] if raw_arr.shape[1] > 1 else raw_arr.flatten()

    num_samples = len(raw_arr)
    if num_samples < _MIN_AUDIO_SAMPLES:
        return False, None, 0.0, f"Áudio excessivamente curto ({num_samples} amostras < {_MIN_AUDIO_SAMPLES})"

    if num_samples > _MAX_AUDIO_SAMPLES:
        return False, None, 0.0, f"Áudio excede limite máximo permitido ({num_samples} amostras > {_MAX_AUDIO_SAMPLES})"

    # 3. Normalization to float32 [-1.0, 1.0]
    if raw_arr.dtype == np.int16:
        float_arr = raw_arr.astype(np.float32) / 32768.0
    elif raw_arr.dtype in (np.float32, np.float64):
        float_arr = raw_arr.astype(np.float32)
        # Clip if out of [-1.0, 1.0] bounds
        np.clip(float_arr, -1.0, 1.0, out=float_arr)
    else:
        return False, None, 0.0, f"Dtype de áudio não suportado: {raw_arr.dtype}"

    # 4. RMS computation for silence detection
    rms = float(np.sqrt(np.mean(float_arr * float_arr)))

    return True, float_arr, rms, None


class OfflineSTT:
    """
    Isolated Offline Speech-to-Text Engine.
    Executes local inference on segmented audio using faster-whisper without internet.
    """

    def __init__(
        self,
        model_size: str = "base",
        compute_type: str = "int8",
        cpu_threads: Optional[int] = None,
        model: Optional[Any] = None,
        local_files_only: bool = True,
    ) -> None:
        self.model_size = model_size
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads or min(4, os.cpu_count() or 4)
        self.local_files_only = local_files_only
        self._lock = threading.Lock()
        self._warmup_thread: Optional[threading.Thread] = None

        # If a model instance is explicitly injected, use it immediately
        if model is not None:
            self._model = model
            self._is_ready = True
        else:
            self._model = None
            self._is_ready = False

    @property
    def is_ready(self) -> bool:
        """True if the underlying model is initialized and ready for transcription."""
        with self._lock:
            return self._is_ready and self._model is not None

    def load_model(self) -> bool:
        """
        Explicitly load the local Whisper model into memory.
        Thread-safe and idempotent.
        """
        with self._lock:
            if self._model is not None and self._is_ready:
                return True

            try:
                from faster_whisper import WhisperModel

                logger.info(
                    f"[OfflineSTT] Loading local model '{self.model_size}' "
                    f"(compute_type={self.compute_type}, threads={self.cpu_threads}, local_only={self.local_files_only})..."
                )

                self._model = WhisperModel(
                    self.model_size,
                    device="cpu",
                    compute_type=self.compute_type,
                    cpu_threads=self.cpu_threads,
                    local_files_only=self.local_files_only,
                )

                # Warm-up pass on dummy silence to ensure graph initialization is complete
                try:
                    dummy = np.zeros(1600, dtype=np.float32)
                    list(self._model.transcribe(dummy, language="pt", beam_size=1)[0])
                except Exception as warm_err:
                    logger.debug(f"[OfflineSTT] Warmup warning: {warm_err}")

                self._is_ready = True
                logger.info(f"[OfflineSTT] Model '{self.model_size}' loaded successfully.")
                return True
            except Exception as e:
                logger.error(f"[OfflineSTT] Failed to load model '{self.model_size}': {e}", exc_info=True)
                self._model = None
                self._is_ready = False
                return False

    def warmup_in_background(
        self,
        wait_event: Optional[threading.Event] = None,
        wait_timeout: float = 15.0,
    ) -> Optional[threading.Thread]:
        """
        Trigger asynchronous model loading in a background daemon thread.
        Thread-safe, non-blocking, and idempotent. Returns the thread if started or active.
        Optionally waits on wait_event before initiating load_model (staggered boot warmup).
        """
        with self._lock:
            if self._is_ready and self._model is not None:
                return None
            if self._warmup_thread is not None and self._warmup_thread.is_alive():
                return self._warmup_thread

            def _worker():
                if wait_event is not None:
                    logger.debug(f"[OfflineSTT] Staggered warmup: awaiting prerequisite event (max {wait_timeout}s)...")
                    wait_event.wait(timeout=wait_timeout)
                t0 = time.monotonic()
                logger.info(f"[OfflineSTT] Background pre-warm starting for '{self.model_size}'...")
                try:
                    success = self.load_model()
                    elapsed = time.monotonic() - t0
                    if success:
                        logger.info(f"[OfflineSTT] Background pre-warm complete in {elapsed:.2f}s.")
                    else:
                        logger.warning(f"[OfflineSTT] Background pre-warm failed after {elapsed:.2f}s.")
                except Exception as exc:
                    logger.warning(f"[OfflineSTT] Background pre-warm exception: {exc}")

            self._warmup_thread = threading.Thread(
                target=_worker,
                daemon=True,
                name=f"OfflineSTT-Warmup-{self.model_size}",
            )
            self._warmup_thread.start()
            return self._warmup_thread

    def unload_model(self) -> None:
        """Release the model from memory and reset readiness flag."""
        with self._lock:
            self._model = None
            self._is_ready = False
            self._warmup_thread = None
            logger.info("[OfflineSTT] Model unloaded.")

    def transcribe(
        self,
        audio: Union[bytes, np.ndarray, None],
        sample_rate: int = STANDARD_SAMPLE_RATE,
        language: str = "pt",
        beam_size: int = 1,
        vad_filter: bool = True,
    ) -> TranscriptionResult:
        """
        Transcribe a block of segmented audio PCM into text.
        Guarantees safe handling of empty buffers, silence, and model errors without raising.
        """
        t0 = time.perf_counter()

        # 1. Validate and convert audio format
        is_valid, float_audio, rms, err = validate_and_prepare_audio(audio, sample_rate=sample_rate)
        if not is_valid or float_audio is None:
            return TranscriptionResult(
                text="",
                language=language,
                duration_s=0.0,
                success=False,
                error=err or "Falha na validação do áudio",
                inference_time_ms=(time.perf_counter() - t0) * 1000.0,
            )

        duration_s = float(len(float_audio)) / float(sample_rate)

        # 2. Silence short-circuit: if audio is completely flat/silent, skip neural forward pass
        if rms <= _SILENCE_RMS_FLOOR:
            return TranscriptionResult(
                text="",
                language=language,
                duration_s=duration_s,
                confidence=1.0,
                no_speech_prob=1.0,
                success=True,
                error=None,
                inference_time_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # 3. Ensure model is loaded
        if not self.is_ready:
            loaded = self.load_model()
            if not loaded or self._model is None:
                return TranscriptionResult(
                    text="",
                    language=language,
                    duration_s=duration_s,
                    success=False,
                    error="Motor STT offline não pôde ser carregado",
                    inference_time_ms=(time.perf_counter() - t0) * 1000.0,
                )

        # 4. Perform transcription
        try:
            with self._lock:
                model = self._model
                if model is None:
                    raise RuntimeError("Model was unloaded concurrently.")

                segments_generator, info = model.transcribe(
                    float_audio,
                    language=language,
                    beam_size=beam_size,
                    best_of=1,
                    temperature=0.0,
                    condition_on_previous_text=False,
                    vad_filter=vad_filter,
                )
                segments_list = list(segments_generator)

            # 5. Extract results and metadata
            parsed_segments = []
            text_parts = []
            total_logprob = 0.0
            total_tokens = 0
            max_no_speech = 0.0

            for seg in segments_list:
                s_text = seg.text.strip()
                if s_text:
                    text_parts.append(s_text)
                no_sp = getattr(seg, "no_speech_prob", 0.0)
                if no_sp > max_no_speech:
                    max_no_speech = no_sp
                avg_lp = getattr(seg, "avg_logprob", 0.0)
                total_logprob += avg_lp
                total_tokens += 1
                parsed_segments.append({
                    "id": getattr(seg, "id", 0),
                    "start": getattr(seg, "start", 0.0),
                    "end": getattr(seg, "end", 0.0),
                    "text": s_text,
                    "avg_logprob": avg_lp,
                    "no_speech_prob": no_sp,
                })

            full_text = " ".join(text_parts).strip()
            avg_lp = (total_logprob / total_tokens) if total_tokens > 0 else -1.0
            confidence = float(np.exp(avg_lp)) if avg_lp < 0 else 0.5
            detected_lang = getattr(info, "language", language)

            infer_ms = (time.perf_counter() - t0) * 1000.0

            return TranscriptionResult(
                text=full_text,
                language=detected_lang,
                duration_s=duration_s,
                segments=parsed_segments,
                confidence=min(1.0, max(0.0, confidence)),
                no_speech_prob=max_no_speech,
                inference_time_ms=infer_ms,
                success=True,
                error=None,
            )

        except Exception as e:
            infer_ms = (time.perf_counter() - t0) * 1000.0
            # Sanitize log: do NOT log audio samples or user words
            logger.error(f"[OfflineSTT] Inference error during transcription: {e}")
            return TranscriptionResult(
                text="",
                language=language,
                duration_s=duration_s,
                success=False,
                error=f"Erro de inferência: {type(e).__name__}",
                inference_time_ms=infer_ms,
            )
