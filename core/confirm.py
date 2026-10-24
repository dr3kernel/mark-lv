"""
core/confirm.py — a confirmation the model cannot forge.

THE PROBLEM WITH THE OLD GATE
    computer_settings guarded shutdown and restart like this:

        confirmed = str(params.get("confirmed", "")).lower()
        if confirmed not in ("yes", "true", "1", "confirm"):
            return "Please confirm by calling again with confirmed=yes."

    `confirmed` is a tool parameter, which means the *model* writes it. Nothing
    stops it from sending confirmed=yes on the first call, and nothing checks
    that a human was ever involved. It is a convention, not a gate — and its
    coverage was two actions, so deleting files and switching off the WiFi the
    assistant is talking over went through with no gate at all.

THE DESIGN HERE
    The confirmation token is issued by the *interface*, never by the model:

      1. An action calls `request(...)` with a callable that does the real work.
      2. This module hands the UI a banner with CONFIRM / CANCEL and returns
         IMMEDIATELY with a sentence for the model to say out loud.
      3. If — and only if — the user presses CONFIRM, the UI calls `resolve()`,
         which runs the stored callable off the Qt thread.

    Nothing blocks. The model keeps talking while the banner is up, so this
    costs no latency at all; in fact it is cheaper than the old gate, which
    burned two tool round trips (reject, then re-call) on every shutdown.

WHAT BELONGS HERE AND WHAT DOES NOT
    Only genuinely irreversible things. Anything that can be reversed should be
    done at once and pushed onto core/undo.py instead — undo is faster than a
    question, and an assistant that asks before every action is one nobody uses.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

# A pending confirmation is abandoned after this long. Chosen to outlast a
# normal "hang on, let me look at the screen" pause without leaving a live
# shutdown button sitting on the HUD for the rest of the day.
TIMEOUT_SECONDS = 90.0


@dataclass
class _Pending:
    key:     str
    title:   str
    detail:  str
    run:     Callable[[], str]
    at:      float


_pending: Optional[_Pending] = None
_lock = threading.Lock()

# Set once at startup by main.py. Signature: (title, detail) -> None for show,
# and () -> None for hide. Both are marshalled onto the Qt thread by the UI.
_show_cb: Optional[Callable[[str, str], None]] = None
_hide_cb: Optional[Callable[[], None]] = None
_log_cb:  Optional[Callable[[str], None]] = None


def bind(show, hide, log=None) -> None:
    """Wire this module to the HUD. Called once from main.py at startup."""
    global _show_cb, _hide_cb, _log_cb
    _show_cb, _hide_cb, _log_cb = show, hide, log


def _log(msg: str) -> None:
    if _log_cb:
        try:
            _log_cb(msg)
        except Exception:
            pass


def request(key: str, title: str, detail: str, run: Callable[[], str]) -> str:
    """Park an irreversible action behind the on-screen gate.

    Returns the sentence the tool should hand back to the model — phrased as an
    instruction so the assistant asks the user out loud in their own language,
    rather than reading an English string verbatim."""
    global _pending

    if _show_cb is None:
        # No interface bound (headless, or a very early call). Refuse rather
        # than silently performing something irreversible.
        return (f"I cannot confirm '{title}' right now because the interface is "
                f"not available, so I have not done it.")

    with _lock:
        _pending = _Pending(key=key, title=title, detail=detail,
                            run=run, at=time.monotonic())

    try:
        _show_cb(title, detail)
    except Exception as e:
        with _lock:
            _pending = None
        return f"Could not ask for confirmation: {e}. Nothing was done."

    _log(f"SYS: Awaiting confirmation — {title}")
    return (
        f"[CONFIRMATION_PENDING] I have put a confirmation on screen for: {title}. "
        f"Say ONE short sentence in the user's own language telling them you need "
        f"them to confirm it on the HUD before you do it. Do not claim it is done."
    )


def resolve(accepted: bool) -> None:
    """Called by the UI when the user presses CONFIRM or CANCEL.

    Runs the stored callable on a worker thread — this is invoked from the Qt
    thread, and shutting the machine down from inside a button handler would
    freeze the interface on its way out."""
    global _pending

    with _lock:
        p, _pending = _pending, None

    if _hide_cb:
        try:
            _hide_cb()
        except Exception:
            pass

    if p is None:
        return

    if time.monotonic() - p.at > TIMEOUT_SECONDS:
        _log(f"SYS: Confirmation expired — {p.title}")
        return

    if not accepted:
        _log(f"SYS: Cancelled — {p.title}")
        return

    def _worker():
        try:
            result = p.run() or "Done."
            _log(f"SYS: Confirmed — {p.title}. {result}")
        except Exception as e:
            _log(f"ERR: {p.title} failed — {e}")

    threading.Thread(target=_worker, daemon=True,
                     name=f"confirm-{p.key}").start()


def pending_title() -> str:
    """'' when nothing is waiting. Lets an action avoid stacking two banners."""
    with _lock:
        if _pending is None:
            return ""
        if time.monotonic() - _pending.at > TIMEOUT_SECONDS:
            return ""
        return _pending.title


EXTERNAL_ACTIONS = {"send_message", "delete_data", "publish", "financial"}


def is_external_action_confirmed(action_type: str, details: dict, explicit_confirmation: dict | None) -> bool:
    """Check if an explicit confirmation token/data accurately confirms the action.

    Requirements:
    - send_message: requires matching receiver/recipient AND exact message text.
    - delete_data: requires matching target.
    - publish: requires matching platform and exact content.
    - financial: requires matching amount and recipient.
    """
    if not explicit_confirmation or not isinstance(explicit_confirmation, dict):
        return False

    if action_type == "send_message":
        req_rcv = str(details.get("recipient", "")).strip()
        req_txt = str(details.get("text", "")).strip()
        conf_rcv = str(explicit_confirmation.get("recipient", "")).strip()
        conf_txt = str(explicit_confirmation.get("text", "")).strip()
        return bool(req_rcv and req_txt and req_rcv == conf_rcv and req_txt == conf_txt)

    if action_type == "delete_data":
        req_target = str(details.get("target", "")).strip()
        conf_target = str(explicit_confirmation.get("target", "")).strip()
        if not req_target or not conf_target:
            return False
        return req_target == conf_target or Path(req_target).name == conf_target

    if action_type == "publish":
        req_plat = str(details.get("platform", "")).strip()
        req_cnt = str(details.get("content", "")).strip()
        conf_plat = str(explicit_confirmation.get("platform", "")).strip()
        conf_cnt = str(explicit_confirmation.get("content", "")).strip()
        return bool(req_plat and req_cnt and req_plat == conf_plat and req_cnt == conf_cnt)

    if action_type == "financial":
        req_amt = str(details.get("amount", "")).strip()
        req_dest = str(details.get("recipient", "") or details.get("destination", "")).strip()
        conf_amt = str(explicit_confirmation.get("amount", "")).strip()
        conf_dest = str(explicit_confirmation.get("recipient", "") or explicit_confirmation.get("destination", "")).strip()
        return bool(req_amt and req_dest and req_amt == conf_amt and req_dest == conf_dest)

    return False


def gate_external_action(
    action_type: str,
    details: dict,
    run_fn: Callable[[], str],
    explicit_confirmation: dict | None = None,
) -> str:
    """Enforces explicit human confirmation on external/irreversible actions.

    If explicit confirmation with exact required fields is verified, executes run_fn immediately.
    Otherwise, parks the action behind the UI confirmation gate (request).
    Without UI or explicit confirmation, execution is strictly refused.
    """
    if is_external_action_confirmed(action_type, details, explicit_confirmation):
        _log(f"SYS: Ação externa '{action_type}' executada com confirmação explícita.")
        return run_fn()

    title = details.get("title") or f"Confirmar {action_type}"
    detail = details.get("detail")
    if not detail:
        if action_type == "send_message":
            detail = f"Destinatário: {details.get('recipient')}\nTexto exato: {details.get('text')}"
        elif action_type == "delete_data":
            detail = f"Apagar dados: {details.get('target')}"
        elif action_type == "publish":
            detail = f"Publicar em: {details.get('platform')}\nConteúdo: {details.get('content')}"
        elif action_type == "financial":
            detail = f"Ação financeira: {details.get('amount')} para {details.get('recipient')}"
        else:
            detail = str(details)

    key = f"{action_type}_{int(time.monotonic())}"
    return request(key=key, title=title, detail=detail, run=run_fn)


def is_auto_resend_allowed(action_type: str = "send_message") -> bool:
    """Prohibits automatic resend after connection failure for unconfirmed messages/actions.
    Never resend a message whose delivery was not confirmed.
    """
    return False

