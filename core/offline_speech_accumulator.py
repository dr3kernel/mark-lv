"""
core/offline_speech_accumulator.py — Modular Speech Accumulator and VAD for JARVIS Mark LV.

Design & Architectural Invariants:
1. Fully Modular & Isolated:
   - Operates in-memory with zero network, filesystem, or hardware access.
   - Does NOT open audio devices, initialize models, or spawn persistent background threads.
   - Decoupled from speech understanding: performs Voice Activity Detection (VAD) and
     segmentation without transcribing or classifying linguistic content.
2. Strict Audio Contract:
   - Expected audio: 16,000 Hz, 1-channel (mono), 16-bit PCM (int16 bytes/ndarray) or normalized float32.
   - Automatic format validation, dimension flattening, and conversion.
3. Robust Energy-Based VAD & Pre-roll Context:
   - Tracks dynamic noise floor and detects speech onset via adaptive energy / RMS thresholds.
   - Preserves configurable pre-speech context (pre-roll) so initial consonants/plosives are never lost.
   - Configurable hangover silence (post-speech silence) to determine true end-of-utterance.
4. Bounded Memory & Safety Caps:
   - Guaranteed bounded memory buffers with strict duration ceilings (min_speech_duration, max_speech_duration).
   - Rejects empty buffers, odd byte lengths, and invalid inputs gracefully without raising.
   - Explicit `reset()` and `force_flush()` lifecycle hooks.
5. Seamless Output Format:
   - Delivers structured `SpeechSegment` objects directly compatible with `core.offline_stt.OfflineSTT`.
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

logger = logging.getLogger("jarvis")

# Standard sample rate for JARVIS Mark LV STT / audio pipeline
STANDARD_SAMPLE_RATE = 16000


class AccumulatorState(str, enum.Enum):
    """Internal state of the speech accumulator."""
    IDLE = "IDLE"          # Listening in silence; maintaining pre-speech ring buffer
    ACTIVE = "ACTIVE"      # Speech detected; actively accumulating utterance blocks


@dataclass(frozen=True)
class VADConfig:
    """Configuration parameters for Voice Activity Detection and speech accumulation."""
    sample_rate: int = STANDARD_SAMPLE_RATE
    speech_threshold_rms: float = 0.025         # Base RMS threshold (matches main.py lvl > 0.025)
    silence_duration_s: float = 0.50            # Consecutive silence required to close utterance (~500 ms)
    pre_speech_context_s: float = 0.30          # Pre-roll context prepended to utterance (~300 ms)
    min_speech_duration_s: float = 0.30         # Minimum valid utterance duration (discards clicks/pops)
    max_speech_duration_s: float = 15.0         # Hard ceiling for a single continuous utterance (15 s)
    adaptive_noise_floor: bool = True           # Whether to track ambient noise floor dynamically
    min_snr_multiplier: float = 1.75            # Multiplier above noise floor for speech trigger
    noise_floor_alpha: float = 0.05             # Smoothing factor for noise floor adaptation


@dataclass
class SpeechSegment:
    """
    Structured container for a completed speech segment ready for transcription.
    Directly consumable by core.offline_stt.OfflineSTT.transcribe().
    """
    audio_bytes: bytes                          # 16-bit PCM little-endian mono bytes
    audio_array: np.ndarray                     # Normalized float32 [-1.0, 1.0] 1-D array
    sample_rate: int = STANDARD_SAMPLE_RATE
    duration_s: float = 0.0
    num_samples: int = 0
    start_timestamp: float = 0.0
    end_timestamp: float = 0.0
    rms: float = 0.0
    is_complete: bool = True

    def to_pcm16_bytes(self) -> bytes:
        """Return 16-bit PCM bytes."""
        return self.audio_bytes

    def to_float32_array(self) -> np.ndarray:
        """Return normalized float32 array in [-1.0, 1.0]."""
        return self.audio_array


def _convert_chunk_to_float32(chunk: Any) -> Optional[np.ndarray]:
    """
    Convert raw input chunk into a 1-D float32 NumPy array normalized to [-1.0, 1.0].
    Returns None if chunk is empty, invalid, or unsupported.
    """
    if chunk is None:
        return None

    try:
        if isinstance(chunk, bytes):
            if len(chunk) == 0 or len(chunk) % 2 != 0:
                return None
            int16_arr = np.frombuffer(chunk, dtype=np.int16)
            return int16_arr.astype(np.float32) / 32768.0

        if isinstance(chunk, np.ndarray):
            if chunk.size == 0:
                return None
            # Flatten multi-channel/2D to 1D mono (channel 0)
            if chunk.ndim > 1:
                flat = chunk[:, 0] if chunk.shape[1] > 1 else chunk.flatten()
            else:
                flat = chunk.flatten()

            if flat.dtype == np.int16:
                return flat.astype(np.float32) / 32768.0
            elif flat.dtype in (np.float32, np.float64):
                float_arr = flat.astype(np.float32)
                np.clip(float_arr, -1.0, 1.0, out=float_arr)
                return float_arr
            else:
                # Unsupported dtype
                return None

        if isinstance(chunk, (list, tuple)):
            if len(chunk) == 0:
                return None
            arr = np.asarray(chunk, dtype=np.float32)
            if arr.size == 0:
                return None
            np.clip(arr, -1.0, 1.0, out=arr)
            return arr

    except Exception as e:
        logger.debug(f"[SpeechAccumulator] Error converting chunk: {e}")
        return None

    return None


class OfflineSpeechAccumulator:
    """
    Deterministic in-memory speech accumulator with energy-based Voice Activity Detection.
    Thread-safe, bounded memory, and zero external I/O.
    """

    def __init__(self, config: Optional[VADConfig] = None) -> None:
        self.config = config or VADConfig()
        self._lock = threading.Lock()

        # Precompute sample counts from duration configs
        self._pre_roll_samples = int(self.config.sample_rate * self.config.pre_speech_context_s)
        self._silence_samples_limit = int(self.config.sample_rate * self.config.silence_duration_s)
        self._min_speech_samples = int(self.config.sample_rate * self.config.min_speech_duration_s)
        self._max_speech_samples = int(self.config.sample_rate * self.config.max_speech_duration_s)

        # Internal buffers
        self._state: AccumulatorState = AccumulatorState.IDLE
        self._pre_roll_buffer: List[np.ndarray] = []
        self._pre_roll_total_samples: int = 0

        self._active_utterance_buffer: List[np.ndarray] = []
        self._active_total_samples: int = 0
        self._consecutive_silence_samples: int = 0

        # Timing and adaptation state
        self._utterance_start_time: float = 0.0
        self._noise_floor: float = 0.005
        self._last_chunk_time: float = 0.0

    @property
    def state(self) -> AccumulatorState:
        with self._lock:
            return self._state

    @property
    def is_speech_active(self) -> bool:
        with self._lock:
            return self._state == AccumulatorState.ACTIVE

    @property
    def noise_floor(self) -> float:
        with self._lock:
            return self._noise_floor

    def reset(self) -> None:
        """Explicitly clear all buffers and reset state to IDLE."""
        with self._lock:
            self._state = AccumulatorState.IDLE
            self._pre_roll_buffer.clear()
            self._pre_roll_total_samples = 0
            self._active_utterance_buffer.clear()
            self._active_total_samples = 0
            self._consecutive_silence_samples = 0
            self._utterance_start_time = 0.0

    def get_stats(self) -> Dict[str, Any]:
        """Return diagnostic metrics without altering internal state."""
        with self._lock:
            return {
                "state": self._state.value,
                "noise_floor": self._noise_floor,
                "pre_roll_samples": self._pre_roll_total_samples,
                "active_samples": self._active_total_samples,
                "consecutive_silence_samples": self._consecutive_silence_samples,
                "accumulated_seconds": round(float(self._active_total_samples) / float(self.config.sample_rate), 3),
            }

    def _calculate_effective_threshold(self) -> float:
        """Calculate dynamic speech threshold based on adaptive noise floor or fixed setting."""
        if not self.config.adaptive_noise_floor:
            return self.config.speech_threshold_rms

        adaptive_thresh = self._noise_floor * self.config.min_snr_multiplier
        return max(self.config.speech_threshold_rms, adaptive_thresh)

    def _append_to_pre_roll(self, chunk: np.ndarray) -> None:
        """Maintain bounded FIFO pre-roll context."""
        self._pre_roll_buffer.append(chunk)
        self._pre_roll_total_samples += len(chunk)

        # Evict oldest chunks while exceeding target pre-roll size
        while self._pre_roll_total_samples > self._pre_roll_samples and len(self._pre_roll_buffer) > 1:
            evicted = self._pre_roll_buffer.pop(0)
            self._pre_roll_total_samples -= len(evicted)

    def feed(
        self,
        chunk: Union[bytes, np.ndarray, list, None],
        timestamp: Optional[float] = None,
    ) -> Optional[SpeechSegment]:
        """
        Feed an incoming block of audio PCM to the accumulator.
        Thread-safe, non-blocking, and bounded.
        
        Returns:
            SpeechSegment when an utterance completes (after silence or hitting max_duration).
            None if silence continues or speech is still accumulating.
        """
        now = timestamp if timestamp is not None else time.monotonic()
        float_chunk = _convert_chunk_to_float32(chunk)
        if float_chunk is None or len(float_chunk) == 0:
            return None

        chunk_samples = len(float_chunk)

        with self._lock:
            self._last_chunk_time = now

            # 1. Compute RMS energy of this chunk
            chunk_rms = float(np.sqrt(np.mean(float_chunk * float_chunk)))
            effective_thresh = self._calculate_effective_threshold()
            is_chunk_speech = (chunk_rms >= effective_thresh)

            # 2. State Machine Processing
            if self._state == AccumulatorState.IDLE:
                if not is_chunk_speech:
                    # Update adaptive background noise floor during quiet periods
                    if self.config.adaptive_noise_floor:
                        self._noise_floor = (
                            (1.0 - self.config.noise_floor_alpha) * self._noise_floor
                            + self.config.noise_floor_alpha * chunk_rms
                        )
                    self._append_to_pre_roll(float_chunk)
                    return None

                # Speech onset detected!
                self._state = AccumulatorState.ACTIVE
                self._utterance_start_time = now - (float(self._pre_roll_total_samples) / float(self.config.sample_rate))
                self._active_utterance_buffer = list(self._pre_roll_buffer)
                self._active_total_samples = self._pre_roll_total_samples
                self._pre_roll_buffer.clear()
                self._pre_roll_total_samples = 0

                self._active_utterance_buffer.append(float_chunk)
                self._active_total_samples += chunk_samples
                self._consecutive_silence_samples = 0
                return None

            else:  # self._state == AccumulatorState.ACTIVE
                self._active_utterance_buffer.append(float_chunk)
                self._active_total_samples += chunk_samples

                if is_chunk_speech:
                    self._consecutive_silence_samples = 0
                else:
                    self._consecutive_silence_samples += chunk_samples

                # Check if silence duration threshold reached (end of speech)
                silence_reached = (self._consecutive_silence_samples >= self._silence_samples_limit)
                max_duration_reached = (self._active_total_samples >= self._max_speech_samples)

                if silence_reached or max_duration_reached:
                    segment = self._build_and_reset_segment(end_time=now)
                    return segment

                return None

    def force_flush(self, timestamp: Optional[float] = None) -> Optional[SpeechSegment]:
        """
        Force immediate closing of an active utterance (e.g. during state transition).
        Returns completed SpeechSegment if accumulated speech meets minimum duration, else None.
        """
        now = timestamp if timestamp is not None else time.monotonic()
        with self._lock:
            if self._state != AccumulatorState.ACTIVE:
                return None
            return self._build_and_reset_segment(end_time=now)

    def _build_and_reset_segment(self, end_time: float) -> Optional[SpeechSegment]:
        """
        Assemble the accumulated audio chunks into a structured SpeechSegment.
        Caller MUST hold self._lock.
        """
        if not self._active_utterance_buffer or self._active_total_samples == 0:
            self._state = AccumulatorState.IDLE
            self._active_utterance_buffer.clear()
            self._active_total_samples = 0
            self._consecutive_silence_samples = 0
            return None

        # Verify minimum speech duration filter (excluding trailing silence hangover)
        speech_samples = self._active_total_samples - self._consecutive_silence_samples
        if speech_samples < self._min_speech_samples:
            logger.debug(
                f"[SpeechAccumulator] Discarded transient sound: {speech_samples} speech samples "
                f"< {self._min_speech_samples} minimum samples"
            )
            self._state = AccumulatorState.IDLE
            self._active_utterance_buffer.clear()
            self._active_total_samples = 0
            self._consecutive_silence_samples = 0
            return None

        # Concatenate float32 array
        concatenated_float32 = np.concatenate(self._active_utterance_buffer)

        # Trim excess trailing silence beyond ~150 ms post-roll padding
        post_padding_samples = int(self.config.sample_rate * 0.15)
        trim_samples = max(0, self._consecutive_silence_samples - post_padding_samples)
        if trim_samples > 0 and len(concatenated_float32) > trim_samples:
            concatenated_float32 = concatenated_float32[:-trim_samples]

        duration_s = float(len(concatenated_float32)) / float(self.config.sample_rate)
        seg_rms = float(np.sqrt(np.mean(concatenated_float32 * concatenated_float32)))

        # Convert to 16-bit PCM little-endian bytes for OfflineSTT compatibility
        clipped_float32 = np.clip(concatenated_float32, -1.0, 1.0)
        pcm_int16 = (clipped_float32 * 32767.0).astype(np.int16)
        audio_bytes = pcm_int16.tobytes()

        segment = SpeechSegment(
            audio_bytes=audio_bytes,
            audio_array=clipped_float32,
            sample_rate=self.config.sample_rate,
            duration_s=round(duration_s, 4),
            num_samples=len(concatenated_float32),
            start_timestamp=self._utterance_start_time,
            end_timestamp=end_time,
            rms=round(seg_rms, 6),
            is_complete=True,
        )

        # Reset state to IDLE
        self._state = AccumulatorState.IDLE
        self._active_utterance_buffer.clear()
        self._active_total_samples = 0
        self._consecutive_silence_samples = 0
        self._utterance_start_time = 0.0

        return segment
