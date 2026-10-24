"""
core/connectivity_monitor.py — Real-time network and AI connectivity monitor.

Distinguishes between:
1. DISCONNECTED: Local Wi-Fi or Ethernet adapter is down / no IP.
2. LOCAL_ONLY: Local network is up, but no external Internet access.
3. AI_UNAVAILABLE: Internet works, but cloud AI endpoints (Gemini) are down or unreachable.
4. ONLINE: Full connectivity (network, internet, and AI service operational).

Provides debounced spoken voice alerts and concise logs on state changes.
Offline spoken alerts use native Windows speech (SAPI5) or Kokoro when cloud TTS is down.
"""

from __future__ import annotations

import concurrent.futures
import enum
import logging
import socket
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger("jarvis")

# Bounded reusable thread pool for parallel network probing (avoids unbounded thread creation)
_probe_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
_probe_executor_lock = threading.Lock()


def _get_probe_executor() -> concurrent.futures.ThreadPoolExecutor:
    global _probe_executor
    with _probe_executor_lock:
        if _probe_executor is None:
            _probe_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=8,
                thread_name_prefix="ConnProbe",
            )
        return _probe_executor


def _probe_socket(host: str, port: int, timeout: float) -> bool:
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


class ConnectivityState(str, enum.Enum):
    ONLINE = "ONLINE"
    AI_UNAVAILABLE = "AI_UNAVAILABLE"
    LOCAL_ONLY = "LOCAL_ONLY"
    DISCONNECTED = "DISCONNECTED"


# User-facing spoken messages on state transitions
STATE_SPEECH_MESSAGES = {
    ConnectivityState.DISCONNECTED: "Wi-Fi desconectado. Entrando em modo offline.",
    ConnectivityState.LOCAL_ONLY: "Sem conexão com a internet. Modo offline ativado.",
    ConnectivityState.AI_UNAVAILABLE: "Servidor de IA indisponível. Operando localmente.",
    ConnectivityState.ONLINE: "Conexão restabelecida. Todos os serviços online.",
}

# Short log messages
STATE_LOG_MESSAGES = {
    ConnectivityState.DISCONNECTED: "SYS: Rede desconectada (Wi-Fi/cabo). Modo offline ativado.",
    ConnectivityState.LOCAL_ONLY: "SYS: Sem acesso à internet. Modo offline ativado.",
    ConnectivityState.AI_UNAVAILABLE: "SYS: Nuvem de IA indisponível. Modo local ativo.",
    ConnectivityState.ONLINE: "SYS: Conexão restabelecida. Serviços online.",
}


def check_local_network() -> bool:
    """Check if the machine has an active, non-loopback network interface."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # 10.255.255.255 doesn't send packets, just asks OS for routing interface
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return not ip.startswith("127.") and not ip.startswith("169.254.")
    except Exception:
        return False


def check_internet(timeout: float = 2.5) -> bool:
    """Verify outbound internet connectivity via multiple resilient global DNS targets in parallel.
    Uses Google Public DNS, Cloudflare, and OpenDNS concurrently.
    """
    executor = _get_probe_executor()
    targets = [
        ("8.8.8.8", 53),
        ("8.8.4.4", 53),
        ("208.67.222.222", 53),
        ("1.1.1.1", 53),
    ]
    futures = [executor.submit(_probe_socket, h, p, timeout) for h, p in targets]
    try:
        for fut in concurrent.futures.as_completed(futures):
            try:
                if fut.result():
                    return True
            except Exception:
                pass
    except Exception:
        pass
    return False


def check_ai_service(timeout: float = 2.5) -> bool:
    """Verify reachability of Gemini Live cloud endpoints in parallel."""
    executor = _get_probe_executor()
    targets = [("generativelanguage.googleapis.com", 443), ("ai.google.dev", 443)]
    futures = [executor.submit(_probe_socket, h, p, timeout) for h, p in targets]
    try:
        for fut in concurrent.futures.as_completed(futures):
            try:
                if fut.result():
                    return True
            except Exception:
                pass
    except Exception:
        pass
    return False


def evaluate_connectivity(timeout: float = 2.5) -> ConnectivityState:
    """
    Evaluate actual physical and logical network status.
    Executes internet and AI reachability probes with bounded timeouts.
    Guarantees distinction between Wi-Fi down, internet down, and AI service down.
    """
    if not check_local_network():
        return ConnectivityState.DISCONNECTED

    t = min(2.5, timeout)
    if not check_internet(timeout=t):
        return ConnectivityState.LOCAL_ONLY

    if not check_ai_service(timeout=t):
        return ConnectivityState.AI_UNAVAILABLE

    return ConnectivityState.ONLINE


def speak_offline_native(text: str, blocking: bool = False) -> None:
    """Speak text using native Windows SAPI5 voice when cloud AI speech is offline.
    Uses PersistentSAPI5Worker when available for zero COM-reinit latency (<0.1ms dispatch).
    Falls back cleanly to dedicated daemon thread if worker is inactive.
    """
    if not text:
        return

    try:
        from core.persistent_sapi5_worker import get_sapi5_worker
        worker = get_sapi5_worker()
        if worker and worker.is_ready:
            worker.speak(text, blocking=blocking)
            return
    except Exception as e:
        logger.debug(f"speak_offline_native worker dispatch fallback: {e}")

    def _worker(msg: str) -> None:
        if sys.platform == "win32":
            try:
                import pythoncom
                pythoncom.CoInitialize()
                try:
                    import win32com.client
                    speaker = win32com.client.Dispatch("SAPI.SpVoice")
                    try:
                        speaker.Speak(msg)
                    finally:
                        del speaker
                    return
                finally:
                    pythoncom.CoUninitialize()
            except Exception as e:
                logger.debug(f"speak_offline_native SAPI error: {e}")
        logger.info(f"[OfflineSpoken]: {msg}")

    if blocking:
        _worker(text)
    else:
        try:
            threading.Thread(target=_worker, args=(text,), daemon=True, name="NativeTTSThread").start()
        except Exception as e:
            logger.debug(f"speak_offline_native thread dispatch error: {e}")


class ConnectivityMonitor:
    """
    Background worker monitoring connection state with debounce/hysteresis and triggering offline policies.
    """

    def __init__(
        self,
        check_interval: float = 3.5,
        required_confirmations: int = 2,
        on_state_change: Optional[Callable[[ConnectivityState, ConnectivityState], None]] = None,
        on_speak: Optional[Callable[[str], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.check_interval = check_interval
        self.required_confirmations = max(1, required_confirmations)
        self._on_state_change = on_state_change
        self._on_speak = on_speak
        self._on_log = on_log

        self._current_state = ConnectivityState.ONLINE
        self._pending_candidate: Optional[ConnectivityState] = None
        self._pending_count: int = 0
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_heartbeat = time.monotonic()
        self._listeners: List[Callable[[ConnectivityState, ConnectivityState], None]] = []

    @property
    def current_state(self) -> ConnectivityState:
        with self._lock:
            return self._current_state

    @property
    def is_online(self) -> bool:
        return self.current_state == ConnectivityState.ONLINE

    def add_listener(self, callback: Callable[[ConnectivityState, ConnectivityState], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[ConnectivityState, ConnectivityState], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def set_state_for_testing(self, new_state: ConnectivityState) -> None:
        """Allow tests to explicitly set state and trigger listeners immediately."""
        with self._lock:
            old_state = self._current_state
            if old_state == new_state:
                return
            self._current_state = new_state
            self._pending_candidate = None
            self._pending_count = 0
        self._notify_state_change(old_state, new_state)

    def process_probe_result(self, raw_state: ConnectivityState) -> Optional[Tuple[ConnectivityState, ConnectivityState]]:
        """
        Apply debounce/hysteresis to a raw probe result.
        Only transitions when raw_state is confirmed across required_confirmations consecutive evaluations.
        Prevents single-packet loss from flapping the confirmed connectivity state.
        """
        old_state = None
        new_state = None
        with self._lock:
            if raw_state == self._current_state:
                self._pending_candidate = None
                self._pending_count = 0
                return None

            if raw_state == self._pending_candidate:
                self._pending_count += 1
            else:
                self._pending_candidate = raw_state
                self._pending_count = 1

            if self._pending_count >= self.required_confirmations:
                old_state = self._current_state
                new_state = raw_state
                self._current_state = raw_state
                self._pending_candidate = None
                self._pending_count = 0

        if old_state is not None and new_state is not None:
            self._notify_state_change(old_state, new_state)
            return old_state, new_state
        return None

    def verify_real_connection(self, force: bool = False) -> ConnectivityState:
        """Perform instantaneous real probe and update state."""
        state = evaluate_connectivity(timeout=1.8)
        if force:
            self.set_state_for_testing(state)
        else:
            self.process_probe_result(state)
        return self.current_state

    def start(self) -> bool:
        with self._lock:
            if self._running and self._thread and self._thread.is_alive():
                return True
            self._running = True
            self._last_heartbeat = time.monotonic()
            self._thread = threading.Thread(
                target=self._monitor_loop,
                daemon=True,
                name="ConnectivityMonitorThread",
            )
            self._thread.start()
        logger.info("ConnectivityMonitor started.")
        return True

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _monitor_loop(self) -> None:
        while self._running:
            self._last_heartbeat = time.monotonic()
            try:
                raw_state = evaluate_connectivity(timeout=2.0)
                self.process_probe_result(raw_state)
            except Exception as e:
                logger.debug(f"ConnectivityMonitor probe error: {e}")

            time.sleep(self.check_interval)

    def _notify_state_change(self, old_state: ConnectivityState, new_state: ConnectivityState) -> None:
        logger.info(f"ConnectivityMonitor: State changed {old_state.value} -> {new_state.value}")

        speech_text = STATE_SPEECH_MESSAGES.get(new_state)
        log_text = STATE_LOG_MESSAGES.get(new_state)

        # 1. UI log
        if log_text and self._on_log:
            try:
                self._on_log(log_text)
            except Exception:
                pass

        # 2. State change callback first (ensures listeners know the state before speech)
        if self._on_state_change:
            try:
                self._on_state_change(old_state, new_state)
            except Exception as e:
                logger.error(f"ConnectivityMonitor on_state_change error: {e}")

        # 3. Spoken alert (purely offline / local native speech)
        if speech_text:
            if self._on_speak:
                try:
                    self._on_speak(speech_text)
                except Exception:
                    speak_offline_native(speech_text)
            else:
                speak_offline_native(speech_text)

        # 4. Registered listeners
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(old_state, new_state)
            except Exception as e:
                logger.error(f"ConnectivityMonitor listener error: {e}")
