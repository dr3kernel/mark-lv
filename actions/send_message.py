import json
import subprocess
import sys
import time
from pathlib import Path
from core import task_manager

_PYAUTOGUI: bool | None = None

def _ensure_pyautogui() -> bool:
    global _PYAUTOGUI
    if "pyautogui" not in globals() or globals()["pyautogui"] is None:
        try:
            import pyautogui as _pag
            _pag.FAILSAFE = True
            _pag.PAUSE    = 0.06
            globals()["pyautogui"] = _pag
            if _PYAUTOGUI is None:
                _PYAUTOGUI = True
        except ImportError:
            globals()["pyautogui"] = None
            if _PYAUTOGUI is None:
                _PYAUTOGUI = False
    if _PYAUTOGUI is not None:
        return _PYAUTOGUI
    return globals().get("pyautogui") is not None

_PYPERCLIP: bool | None = None

def _ensure_pyperclip() -> bool:
    global _PYPERCLIP
    if "pyperclip" not in globals() or globals()["pyperclip"] is None:
        try:
            import pyperclip as _pc
            globals()["pyperclip"] = _pc
            if _PYPERCLIP is None:
                _PYPERCLIP = True
        except ImportError:
            globals()["pyperclip"] = None
            if _PYPERCLIP is None:
                _PYPERCLIP = False
    if _PYPERCLIP is not None:
        return _PYPERCLIP
    return globals().get("pyperclip") is not None

def __getattr__(name: str):
    if name == "_PYAUTOGUI":
        return _ensure_pyautogui()
    if name == "_PYPERCLIP":
        return _ensure_pyperclip()
    if name == "pyautogui":
        _ensure_pyautogui()
        return globals().get("pyautogui")
    if name == "pyperclip":
        _ensure_pyperclip()
        return globals().get("pyperclip")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

def _get_os() -> str:
    try:
        cfg = json.loads(
            (_base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8")
        )
        return cfg.get("os_system", "windows").lower()
    except Exception:
        return "windows"


def _require_pyautogui():
    if not _ensure_pyautogui():
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _paste_text(text: str) -> None:
    if task_manager.is_cancelled():
        return
    _require_pyautogui()

    os_name = _get_os()
    paste_hotkey = ("command", "v") if os_name == "mac" else ("ctrl", "v")

    if _ensure_pyperclip():
        old_clip = None
        try:
            old_clip = pyperclip.paste()
        except Exception:
            pass
        pyperclip.copy(text)
        time.sleep(0.15)
        if task_manager.is_cancelled():
            if old_clip is not None:
                try:
                    pyperclip.copy(old_clip)
                except Exception:
                    pass
            return
        pyautogui.hotkey(*paste_hotkey)
        time.sleep(0.1)
        if old_clip is not None:
            try:
                pyperclip.copy(old_clip)
            except Exception:
                pass
    else:
        for ch in text:
            if task_manager.is_cancelled():
                return
            pyautogui.write(ch)
            time.sleep(0.03)


def _clear_and_paste(text: str) -> None:
    if task_manager.is_cancelled():
        return
    _require_pyautogui()
    os_name = _get_os()
    select_all = ("command", "a") if os_name == "mac" else ("ctrl", "a")
    pyautogui.hotkey(*select_all)
    time.sleep(0.1)
    if task_manager.is_cancelled():
        return
    pyautogui.press("delete")
    time.sleep(0.1)
    _paste_text(text)

def _open_app(app_name: str) -> bool:
    if task_manager.is_cancelled():
        return False
    _require_pyautogui()
    os_name = _get_os()

    try:
        if os_name == "windows":
            pyautogui.press("win")
            time.sleep(0.5)
            if task_manager.is_cancelled():
                return False
            _paste_text(app_name)
            time.sleep(0.6)
            if task_manager.is_cancelled():
                return False
            pyautogui.press("enter")
            time.sleep(2.5)
            return True

        elif os_name == "mac":
            result = subprocess.run(
                ["open", "-a", app_name],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                result = subprocess.run(
                    ["open", "-a", f"{app_name}.app"],
                    capture_output=True, text=True, timeout=10,
                )
            time.sleep(2.5)
            return result.returncode == 0

        else: 
            launched = False
            for launcher in [
                ["gtk-launch", app_name.lower()],
                [app_name.lower()],
            ]:
                try:
                    subprocess.Popen(
                        launcher,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    launched = True
                    break
                except FileNotFoundError:
                    continue
            time.sleep(2.5)
            return launched

    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open {app_name}: {e}")
        return False


def _open_browser_url(url: str) -> bool:
    import webbrowser
    try:
        webbrowser.open(url)
        time.sleep(4.0) 
        return True
    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open browser: {e}")
        return False

def _search_in_app(query: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    search_hotkey = ("command", "f") if os_name == "mac" else ("ctrl", "f")

    pyautogui.hotkey(*search_hotkey)
    time.sleep(0.5)
    _clear_and_paste(query)
    time.sleep(1.0)

def _desktop_send(app_name: str, receiver: str, message: str) -> str:
    if not _open_app(app_name):
        return f"Could not open {app_name}."

    time.sleep(1.0)
    _search_in_app(receiver)
    pyautogui.press("enter")
    time.sleep(0.8)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)
    return f"Message sent to {receiver} via {app_name}."

def _send_whatsapp(receiver: str, message: str) -> str:
    """WhatsApp goes through the verified driver when there is one.

    _desktop_send below is a sequence of keystrokes with sleeps between them:
    it presses Win, types the app name, presses Ctrl+F, types the contact,
    presses Enter twice and reports success — without ever reading back which
    window received any of that. When the machine is a second slower than the
    sleeps assume, the whole sequence lands somewhere else and the user is
    still told the message was sent.

    plugins/_whatsapp_core.py already drives WhatsApp properly for the calling
    plugins: it finds the real window, opens the conversation, checks the
    conversation is the right person's, types, and confirms the box emptied
    before it says "sent". Using it here costs nothing and removes the one
    failure that matters — a message reported as delivered that never left.

    The blind path stays as the fallback for a machine where the driver cannot
    run at all (the plugin file removed, a missing dependency, no WhatsApp).
    But once the driver HAS run, its answer stands: falling back after it
    refused to send is how a message ends up typed into the wrong
    conversation, which is worse than not sending it.
    """
    try:
        from plugins import _whatsapp_core as wa
    except Exception as e:
        print(f"[SendMessage] WhatsApp driver unavailable ({e}) — typing blind.")
        return _desktop_send("WhatsApp", receiver, message)

    try:
        transport, why = wa.get()
    except Exception as e:
        print(f"[SendMessage] WhatsApp driver failed to start ({e}) — typing blind.")
        return _desktop_send("WhatsApp", receiver, message)

    if transport is None:
        print(f"[SendMessage] {why} — typing blind.")
        return _desktop_send("WhatsApp", receiver, message)

    sent, failure = transport.send_message_to(receiver, message)
    if sent:
        return f"Message sent to {receiver} via WhatsApp."
    return (f"The message to {receiver} was NOT sent on WhatsApp: {failure}. "
            f"Tell the user plainly that it was not sent, and why - do not "
            f"say it was sent.")

def _send_telegram(receiver: str, message: str) -> str:
    return _desktop_send("Telegram", receiver, message)

def _send_signal(receiver: str, message: str) -> str:
    return _desktop_send("Signal", receiver, message)


def _send_discord(receiver: str, message: str) -> str:
    return _desktop_send("Discord", receiver, message)


def _send_instagram(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.instagram.com/direct/new/"):
        return "Could not open Instagram in browser."

    _paste_text(receiver)
    time.sleep(1.5)

    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")   
    time.sleep(0.4)

    for _ in range(4):
        pyautogui.press("tab")
        time.sleep(0.15)
    pyautogui.press("enter")
    time.sleep(2.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Instagram."


def _send_messenger(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.messenger.com/"):
        return "Could not open Messenger in browser."


    _search_in_app(receiver)
    time.sleep(0.5)
    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(1.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Messenger."

_PLATFORM_MAP = [
    ({"whatsapp", "wp", "wapp"},              _send_whatsapp),
    ({"telegram", "tg"},                      _send_telegram),
    ({"instagram", "ig", "insta"},            _send_instagram),
    ({"signal"},                               _send_signal),
    ({"discord"},                              _send_discord),
    ({"messenger", "facebook", "fb"},         _send_messenger),
]


def _resolve_platform(platform_str: str):
    key = platform_str.lower().strip()
    for keywords, handler in _PLATFORM_MAP:
        if any(k in key for k in keywords):
            return handler
    return lambda r, m: _desktop_send(platform_str.strip().title(), r, m)


def send_message(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params       = parameters or {}
    receiver     = params.get("receiver", "").strip()
    raw_text     = (params.get("message_text") or params.get("message") or "").strip()
    platform     = params.get("platform", "whatsapp").strip()

    from core.text_quality import revise_text
    message_text = revise_text(raw_text)

    if task_manager.is_cancelled():
        return "Action cancelled."

    task = task_manager.get_active_task()
    created_local_task = False
    if task is None:
        task = task_manager.create_task(name=f"send_message_{platform}", steps=["send_message"])
        task.start()
        created_local_task = True

    if not receiver:
        if created_local_task and task:
            task.complete("No recipient")
        return "Please specify a recipient."
    if not message_text:
        if created_local_task and task:
            task.complete("No content")
        return "Please specify the message content."
    if not _ensure_pyautogui():
        return "Envio de mensagem via automação de desktop indisponível no celular."

    def _execute_send() -> str:
        preview = message_text[:50] + ("…" if len(message_text) > 50 else "")
        print(f"[SendMessage] 📨 {platform} → {receiver}: {preview}")
        if player:
            player.write_log(f"[msg] {platform} → {receiver}")

        try:
            handler = _resolve_platform(platform)
            result  = handler(receiver, message_text)
        except Exception as e:
            result = f"Could not send message: {e}"

        # "NOT sent" contains "sent". The old test read that as a success and put a
        # tick next to a message that never went.
        lowered = result.lower()
        ok = "sent" in lowered and "not sent" not in lowered
        print(f"[SendMessage] {'✅' if ok else '❌'} {result}")
        if player:
            player.write_log(f"[msg] {result}")

        if ok:
            from core import undo
            undo.register_irreversible(
                action_name="send_message",
                target=f"{receiver} ({platform})",
                message=message_text[:50],
            )
        if created_local_task and task:
            if not ok or task_manager.is_cancelled():
                task.cancel(result[:100])
            else:
                task.complete(result[:100])
        return result

    from core import confirm
    conf_data = None
    if "confirmed_receiver" in params or "confirmed_text" in params:
        conf_data = {
            "recipient": params.get("confirmed_receiver", ""),
            "text": params.get("confirmed_text", ""),
        }
    elif params.get("confirmed") in (True, "true", "yes", "1") and (params.get("confirm_recipient") or params.get("confirm_text")):
        conf_data = {
            "recipient": params.get("confirm_recipient", ""),
            "text": params.get("confirm_text", ""),
        }

    if conf_data and "text" in conf_data and conf_data["text"] == raw_text:
        conf_data["text"] = message_text

    return confirm.gate_external_action(
        action_type="send_message",
        details={
            "recipient": receiver,
            "text": message_text,
            "platform": platform,
            "title": f"Enviar mensagem para {receiver} via {platform}",
            "detail": f"Destinatário: {receiver}\nTexto revisado: {message_text}",
        },
        run_fn=_execute_send,
        explicit_confirmation=conf_data,
    )


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "send_message",
    "description": (
        "Sends a text message via WhatsApp, Telegram, or another messaging "
        "platform. Write 'message_text' in the USER'S OWN LANGUAGE, exactly "
        "what they asked to be said. If the result says the message was NOT "
        "sent, repeat that plainly along with the reason it gives — never "
        "tell the user a message was sent unless the result said it was."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "receiver": {
                "type": "STRING",
                "description": "Recipient contact name"
            },
            "message_text": {
                "type": "STRING",
                "description": "The message to send"
            },
            "platform": {
                "type": "STRING",
                "description": "Platform: WhatsApp, Telegram, etc."
            }
        },
        "required": [
            "receiver",
            "message_text",
            "platform"
        ]
    },
    "handler": send_message,
}
