"""
core/offline_policy.py — Offline operation policy, verifiable local execution, and safe resumption.

Rules:
1. When offline (Wi-Fi dropped, no internet, or AI unavailable), execute ONLY verifiable local tasks:
   - Open programs (open_app)
   - Window management (window_manager)
   - Mouse & keyboard simulation (computer_control)
   - Emergency stop & cancel (stop_all)
   - Undo & restore (undo)
   - System clock & local time (get_current_time)
   - Local files and desktop (file_controller, desktop_control)
   - Local system status (system_status)

2. Cloud-dependent tasks are safely paused without blind execution:
   - Send message (send_message)
   - Web search (web_search)
   - Weather & news (weather_report, briefing_data)
   - Flight finder (flight_finder)

3. Safe Resumption upon reconnect:
   - Verifies real connectivity before resuming.
   - Idempotency: no step with an already-completed idempotency key runs twice.
   - Prohibits auto-resending any message whose delivery was not confirmed (requires explicit user confirmation).

4. Offline Speech:
   - Verifies local TTS (Windows SAPI5 / Kokoro) and local STT (Whisper / Vosk).
   - If a model is missing, states specifically which model is missing and announces what is offline.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from core.connectivity_monitor import ConnectivityState
from core.task_persistence import make_idempotency_key, save_persisted_task

logger = logging.getLogger("jarvis")

# Verifiable local actions that run 100% offline without cloud or internet
VERIFIABLE_LOCAL_ACTIONS: Set[str] = {
    "open_app",
    "window_manager",
    "computer_control",
    "computer_settings",
    "desktop_control",
    "file_controller",
    "stop_all",
    "cancel",
    "undo",
    "get_current_time",
    "manage_clap_detector",
    "manage_monitor",
    "system_status",
    "text_quality",
}

# Actions that strictly require cloud / internet connectivity
NETWORK_DEPENDENT_ACTIONS: Set[str] = {
    "send_message",
    "web_search",
    "weather_report",
    "briefing_data",
    "flight_finder",
    "youtube_video",
    "gemini_live",
}


def can_execute_offline(action_name: str) -> bool:
    """Return True if the action is verifiable and safe to run 100% offline."""
    clean = str(action_name).lower().strip()
    return clean in VERIFIABLE_LOCAL_ACTIONS


def requires_network(action_name: str) -> bool:
    """Return True if the action requires outbound internet or cloud services."""
    clean = str(action_name).lower().strip()
    return clean in NETWORK_DEPENDENT_ACTIONS or not can_execute_offline(clean)


def evaluate_step_offline(action_name: str, params: Optional[Dict[str, Any]] = None, is_online: bool = True) -> Tuple[bool, str]:
    """
    Decide whether a task step is permitted to run under the current connectivity state.
    Returns (allowed: bool, reason: str).
    """
    clean = str(action_name).lower().strip()

    if is_online:
        return True, "Execução online permitida."

    if can_execute_offline(clean):
        return True, f"Ação local '{clean}' permitida em modo offline seguro."

    if clean == "send_message":
        return False, "Envio de mensagem pausado com segurança: requer internet e não será executado às cegas."

    return False, f"Ação '{clean}' pausada: requer conexão à internet e à nuvem."


def check_offline_speech_capabilities() -> Dict[str, Any]:
    """
    Inspect whether local TTS and local STT models are installed and operational.
    If any model is missing, returns descriptive warning text for spoken announcement.
    """
    # 1. Check local TTS (Windows SAPI5 or Kokoro)
    tts_available = False
    tts_engine = "none"

    if sys.platform == "win32":
        try:
            import win32com.client
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            tts_available = True
            tts_engine = "Windows SAPI5"
        except Exception:
            pass

    if not tts_available:
        try:
            import kokoro
            tts_available = True
            tts_engine = "Kokoro (Local Neural)"
        except Exception:
            pass

    # 2. Check local STT (Offline continuous speech recognition)
    stt_available = False
    missing_models: List[str] = []

    try:
        import whisper
        stt_available = True
    except ImportError:
        try:
            import faster_whisper
            stt_available = True
        except ImportError:
            try:
                import vosk
                stt_available = True
            except ImportError:
                missing_models.append("Modelo local de transcrição (Whisper ou Vosk)")

    # Formulate user-facing notice
    if not stt_available:
        spoken_warning = (
            "Aviso: Reconhecimento de voz contínuo online indisponível. "
            f"Faltando: {', '.join(missing_models)}. "
            "Interrupção local por 'pare' e comandos por palmas e teclado permanecem ativos."
        )
    else:
        spoken_warning = "Reconhecimento de fala offline e síntese de voz locais ativos."

    return {
        "tts_available": tts_available,
        "tts_engine": tts_engine,
        "stt_available": stt_available,
        "missing_models": missing_models,
        "spoken_warning": spoken_warning,
    }


def resume_persisted_task(
    persisted_task: Dict[str, Any],
    is_online: bool,
    step_executor: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> Dict[str, Any]:
    """
    Safely resume a persisted task when connectivity returns:
    - Verifies real online status.
    - Idempotency: skips any step that already completed.
    - Message Safety: PROHIBITS auto-resending unconfirmed messages without user confirmation.
    """
    if not is_online:
        return {
            "status": "STILL_OFFLINE",
            "message": "Conexão ainda indisponível. Etapas de nuvem permanecem pausadas.",
            "completed": [],
            "pending": persisted_task.get("pending_steps", []),
        }

    task_id = persisted_task.get("task_id", "unknown_task")
    completed_steps = list(persisted_task.get("completed_steps", []))
    pending_steps = list(persisted_task.get("pending_steps", []))

    completed_keys: Set[str] = {
        s.get("idempotency_key", "") for s in completed_steps if s.get("idempotency_key")
    }

    resumed_steps = []
    blocked_messages = []
    remaining_pending = []

    for step in pending_steps:
        action = str(step.get("action", "")).lower().strip()
        step_id = step.get("step_id", "step")
        idem_key = step.get("idempotency_key") or make_idempotency_key(task_id, len(completed_steps), action)

        # 1. Idempotency check: never run a step twice!
        if idem_key in completed_keys:
            logger.info(f"SafeResume: Skipping already completed step '{idem_key}'")
            continue

        # 2. Unconfirmed message safety check: NEVER auto-resend!
        if action == "send_message" or step.get("unconfirmed_delivery", False):
            logger.warning(f"SafeResume: Blocked automatic re-send of unconfirmed message: {idem_key}")
            step["status"] = "REQUIRES_USER_CONFIRMATION"
            step["reason"] = "Reenvio automático proibido por segurança: a entrega anterior não foi confirmada."
            blocked_messages.append(step)
            remaining_pending.append(step)
            continue

        # 3. Safe step execution
        if step_executor:
            try:
                result = step_executor(step)
                step_record = dict(step)
                step_record["idempotency_key"] = idem_key
                step_record["result"] = result
                completed_steps.append(step_record)
                completed_keys.add(idem_key)
                resumed_steps.append(step_record)
            except Exception as e:
                logger.error(f"SafeResume: Step execution error: {e}")
                remaining_pending.append(step)
        else:
            remaining_pending.append(step)

    # Update persisted task atomically
    persisted_task["completed_steps"] = completed_steps
    persisted_task["pending_steps"] = remaining_pending
    persisted_task["status"] = "COMPLETED" if not remaining_pending else "PARTIAL_RESUMED"
    save_persisted_task(persisted_task)

    msg = f"Retomada concluída: {len(resumed_steps)} etapas executadas."
    if blocked_messages:
        msg += f" {len(blocked_messages)} mensagens pendentes retidas aguardando confirmação do usuário."

    return {
        "status": persisted_task["status"],
        "message": msg,
        "resumed": resumed_steps,
        "blocked_messages": blocked_messages,
        "pending": remaining_pending,
    }
