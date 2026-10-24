"""
core/undo.py — shared undo stack for every action that changes state.

WHY THIS EXISTS
    A voice assistant misunderstands. When it does, "sorry" is not a remedy —
    the file is already in another folder and the brightness is already at 10%.
    Before this module the only recovery was to fix it by hand.

    Act immediately, remember how to reverse it, and let the user say "undo".
    Confirmation is reserved for the handful of actions that genuinely cannot
    be reversed (see core/confirm.py).

HONEST UNDO & CLOSING
    - Specific resources: tabs, files, configurations are tracked with their
      identity and exact restoration mechanism.
    - Closing: closes ONLY the specific tab/window created by the task, never
      the entire browser or unrelated tabs, and verifies the result.
    - Irreversible actions (sent messages): JARVIS must honestly state that
      sent messages cannot be reversed, never promising to undo them.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

# How many operations we keep.
MAX_DEPTH = 10


@dataclass
class _Entry:
    label: str                                      # human sentence, spoken back to the user
    undo: Callable[[], str]                         # returns a short result string
    resource_type: str = ""                         # "tab", "file", "config", "message", etc.
    resource_id: str = ""                           # unique resource identifier (URL, file path, key)
    restore_info: dict = field(default_factory=dict)# details for restoring
    reversible: bool = True                         # False for irreversible operations like messages
    at: float = field(default_factory=time.monotonic)


_stack: list[_Entry] = []
_lock = threading.Lock()


def push_undo(
    label: str,
    undo_fn: Optional[Callable[[], str]] = None,
    resource_type: str = "",
    resource_id: str = "",
    restore_info: dict | None = None,
    reversible: bool = True,
) -> None:
    """Record an action and how to reverse it (or that it is irreversible).

    Called from action handlers, which run in executor threads — hence the
    lock. Never raises: a broken undo registration must not take down the
    action that actually succeeded.
    """
    fn = undo_fn if callable(undo_fn) else (lambda: "")
    entry = _Entry(
        label=str(label)[:120],
        undo=fn,
        resource_type=resource_type,
        resource_id=str(resource_id),
        restore_info=restore_info or {},
        reversible=reversible,
    )
    try:
        with _lock:
            _stack.append(entry)
            while len(_stack) > MAX_DEPTH:
                _stack.pop(0)
    except Exception as e:
        print(f"[Undo] push failed: {e}")


def register_tab_opened(
    browser: str,
    page: Any,
    close_fn: Callable[[], str],
    url: str = "",
) -> None:
    """Record an opened browser tab and how to close ONLY that specific tab."""
    push_undo(
        label=f"aba aberta ({url or 'nova aba'})",
        undo_fn=close_fn,
        resource_type="tab",
        resource_id=f"{browser}:{url or 'tab'}",
        restore_info={"action": "close_tab", "browser": browser, "url": url},
        reversible=True,
    )


def register_file_moved(
    src: str | Path,
    dst: str | Path,
    restore_fn: Callable[[], str],
) -> None:
    """Record a moved file and how to return it to the origin path."""
    push_undo(
        label=f"arquivo movido: {Path(src).name} → {Path(dst).parent.name}/",
        undo_fn=restore_fn,
        resource_type="file",
        resource_id=str(dst),
        restore_info={"action": "move_file", "from": str(src), "to": str(dst)},
        reversible=True,
    )


def register_config_changed(
    key: str,
    old_val: Any,
    new_val: Any,
    restore_fn: Callable[[], str],
) -> None:
    """Record a modified setting/config and how to restore the previous value."""
    push_undo(
        label=f"config '{key}' alterada ({old_val} → {new_val})",
        undo_fn=restore_fn,
        resource_type="config",
        resource_id=str(key),
        restore_info={"action": "change_config", "key": str(key), "old_value": old_val, "new_value": new_val},
        reversible=True,
    )


def register_irreversible(
    action_name: str,
    target: str,
    message: str = "",
) -> None:
    """Record an action that CANNOT be reversed (e.g. sent message).
    Ensures JARVIS honestly states it is irreversible instead of promising to undo.
    """
    push_undo(
        label=f"envio de mensagem para {target}",
        undo_fn=lambda: f"Mensagem enviada não é reversível. Não posso desfazer o envio de mensagem para '{target}'.",
        resource_type="message" if "message" in action_name else "irreversible",
        resource_id=target,
        restore_info={"action": action_name, "target": target, "message": message},
        reversible=False,
    )


def can_undo() -> bool:
    with _lock:
        return bool(_stack)


def peek() -> str:
    """Label of the operation that `undo_last()` would reverse, or ''."""
    with _lock:
        return _stack[-1].label if _stack else ""


def peek_entry() -> Optional[_Entry]:
    with _lock:
        return _stack[-1] if _stack else None


def history() -> list[str]:
    """Most recent first — used by the UI panel and the `undo` tool's list mode."""
    with _lock:
        return [e.label for e in reversed(_stack)]


def undo_last() -> str:
    """Reverse the most recent reversible operation, or honestly refuse if irreversible.

    The entry is popped *before* running so a failing undo cannot be retried
    forever against a world that has already moved on.
    """
    with _lock:
        entry = _stack.pop() if _stack else None

    if entry is None:
        return ("There is nothing to undo. I only track things I changed myself — "
                "files I moved or wrote, and settings I adjusted.")

    # Honest handling of irreversible operations (e.g. sent message)
    if not entry.reversible or entry.resource_type == "message":
        target = entry.resource_id or entry.label
        return (f"Mensagem enviada não é reversível. O JARVIS não pode desfazer "
                f"o envio de mensagens já entregues para '{target}'.")

    try:
        detail = entry.undo() or ""
    except Exception as e:
        return f"Could not undo '{entry.label}': {e}"

    return f"Undone: {entry.label}." + (f" {detail}" if detail else "")


def clear() -> None:
    """Forget the stack. Called when the app shuts down so closures holding old
    file contents do not outlive the session."""
    with _lock:
        _stack.clear()
