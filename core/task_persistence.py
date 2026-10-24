"""
core/task_persistence.py — Atomic local task persistence without SQLite.

Stores active task state (user request, completed steps, pending steps, idempotency keys)
atomically on disk using core.safe_io.save_atomic.
Strict privacy enforcement: strips or redacts passwords, tokens, API keys, and private message bodies.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.safe_io import save_atomic, load_json_safe

logger = logging.getLogger("jarvis")

DEFAULT_TASK_FILE = Path("data") / "active_task.json"

# Keys whose values must never be stored in plaintext in local task files
SENSITIVE_KEY_PATTERNS = re.compile(
    r"(password|passwd|token|secret|api_key|auth|credential|private|body|message_content|text_message)",
    re.IGNORECASE,
)


def sanitize_value(key: str, val: Any) -> Any:
    """Redact sensitive keys and nested values."""
    if SENSITIVE_KEY_PATTERNS.search(str(key)):
        return "[REDACTED_FOR_PRIVACY]"

    if isinstance(val, dict):
        return {k: sanitize_value(k, v) for k, v in val.items()}
    elif isinstance(val, list):
        return [sanitize_value(key, item) for item in val]
    elif isinstance(val, str):
        # Redact obvious token strings (e.g. AIza..., Bearer ...)
        if re.match(r"^(AIza[0-9A-Za-z-_]{35}|Bearer\s+[A-Za-z0-9._-]+)", val.strip()):
            return "[REDACTED_FOR_PRIVACY]"
        return val
    return val


def sanitize_task_data(task_data: Dict[str, Any]) -> Dict[str, Any]:
    """Return safe copy of task data with all credentials and private messages removed."""
    sanitized: Dict[str, Any] = {}
    for k, v in task_data.items():
        if k in ("completed_steps", "pending_steps") and isinstance(v, list):
            safe_steps = []
            for step in v:
                if isinstance(step, dict):
                    safe_step = dict(step)
                    # If this is a send_message action, aggressively redact message parameters
                    action_name = str(safe_step.get("action", "")).lower()
                    if "message" in action_name or "send" in action_name:
                        params = safe_step.get("params", {})
                        if isinstance(params, dict):
                            safe_params = dict(params)
                            for pk in list(safe_params.keys()):
                                if pk in ("message", "text", "body", "content"):
                                    safe_params[pk] = "[REDACTED_PRIVATE_MESSAGE]"
                            safe_step["params"] = safe_params
                    if "params" in safe_step:
                        safe_step["params"] = sanitize_value("params", safe_step["params"])
                    safe_steps.append(safe_step)
                else:
                    safe_steps.append(step)
            sanitized[k] = safe_steps
        else:
            sanitized[k] = sanitize_value(k, v)
    return sanitized


def make_idempotency_key(task_id: str, step_index: int, action: str) -> str:
    """Create a deterministic idempotency key for a task step."""
    clean_action = re.sub(r"[^a-zA-Z0-9_]", "", action.lower())
    return f"{task_id}::step_{step_index}::{clean_action}"


def save_persisted_task(
    task_data: Dict[str, Any],
    file_path: Optional[Path | str] = None,
) -> Path:
    """
    Atomically persist current task to disk.
    Guarantees no half-written or corrupt files even on power loss.
    """
    path = Path(file_path) if file_path is not None else DEFAULT_TASK_FILE
    safe_data = sanitize_task_data(task_data)
    safe_data["updated_at"] = time.time()

    target = save_atomic(path, safe_data, keep_backup=True, indent=2)
    logger.debug(f"Task persisted atomically to {target}")
    return target


def load_persisted_task(file_path: Optional[Path | str] = None) -> Optional[Dict[str, Any]]:
    """Load active persisted task. Returns None if file does not exist or is empty."""
    path = Path(file_path) if file_path is not None else DEFAULT_TASK_FILE
    if not path.exists():
        return None
    try:
        data = load_json_safe(path, max_bytes=500_000, allowed_types=(dict,))
        return data if isinstance(data, dict) else None
    except Exception as e:
        logger.warning(f"Failed to load persisted task: {e}")
        return None


def clear_persisted_task(file_path: Optional[Path | str] = None) -> None:
    """Remove active task file upon successful completion or user cancellation."""
    path = Path(file_path) if file_path is not None else DEFAULT_TASK_FILE
    if path.exists():
        try:
            path.unlink()
            bak = path.with_suffix(path.suffix + ".bak")
            if bak.exists():
                bak.unlink()
            logger.debug(f"Cleared persisted task at {path}")
        except Exception as e:
            logger.debug(f"Error clearing persisted task: {e}")
