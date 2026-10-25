from __future__ import annotations
import platform as _platform
import subprocess as _subprocess

# ── Nuclear: force CREATE_NO_WINDOW on EVERY subprocess call on Windows ───────
# This patches Popen itself, so no per-file flag is needed anywhere.
if _platform.system() == "Windows":
    _OrigPopen = _subprocess.Popen

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | _subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)   # drop any stale/shared STARTUPINFO
            super().__init__(args, **                       kw)

    _subprocess.Popen = _Popen


# ── Console must survive non-UTF-8 code pages ────────────────────────────────
# Every status line in this file carries an emoji, and on a legacy Windows
# console the active code page is the system one — cp1254 in Turkey, cp1251 in
# Russia, cp932 in Japan. Printing an emoji there raises UnicodeEncodeError, and
# because most of these prints sit inside the receive loop it takes the session
# down on startup. Reconfiguring to UTF-8 with a replacement fallback costs
# nothing and makes the app launch the same way in every locale.
import sys as _sys

for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(_sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass          # pythonw / redirected pipes / anything exotic — never fatal

# ─────────────────────────────────────────────────────────────────────────────

import asyncio
import contextlib
import os
import re
import threading
import time
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

try:
    import websockets.exceptions as _ws_exceptions
    _WS_DROP_EXC = (_ws_exceptions.ConnectionClosed,)
except ImportError:
    _WS_DROP_EXC = ()

try:
    import google.genai.errors as _genai_errors
    _GENAI_DROP_EXC = (_genai_errors.APIError,)
except ImportError:
    _GENAI_DROP_EXC = ()

_KNOWN_LIVE_DROP_EXCEPTIONS = _WS_DROP_EXC + _GENAI_DROP_EXC + (ConnectionAbortedError, ConnectionResetError)


def _parse_time_left(val: object) -> float:
    """Parse time_left from LiveServerGoAway (can be float, int, str like '10s', or timedelta)."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return max(0.0, float(val))
    s = str(val).strip().lower()
    if s.endswith("s"):
        s = s[:-1].strip()
    try:
        return max(0.0, float(s))
    except (ValueError, TypeError):
        return 0.0

import numpy as np
from ui import JarvisUI
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    save_session_summary, pop_last_session,
    search_memory, set_trim_notifier,
)
from core.prompt_safety import wrap_untrusted, sanitize_text
from core import payload_guard
from core import task_manager

# ── Lazy Module Loading for High-Latency Imports (Etapa 2D.5.7C - G3) ────────
# Defers importing google.genai (~1.2s-3.0s), sounddevice (~0.5s-1.0s), and
# actions.screen_processor (~0.1s-0.3s) until first runtime access inside
# JarvisLive or background runner, allowing JarvisUI window to render immediately.
class _LazyModule:
    """Thread-safe transparent proxy that defers importing heavy modules until first attribute access."""
    __slots__ = ("_loader", "_mod", "_name", "_lock")

    def __init__(self, name: str, loader):
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_loader", loader)
        object.__setattr__(self, "_mod", None)
        object.__setattr__(self, "_lock", threading.Lock())

    def _get_mod(self):
        mod = object.__getattribute__(self, "_mod")
        if mod is None:
            with object.__getattribute__(self, "_lock"):
                mod = object.__getattribute__(self, "_mod")
                if mod is None:
                    loader = object.__getattribute__(self, "_loader")
                    name = object.__getattribute__(self, "_name")
                    mod = loader()
                    object.__setattr__(self, "_mod", mod)
                    globals()[name] = mod
        return mod

    def __getattr__(self, attr):
        return getattr(self._get_mod(), attr)

    def __call__(self, *args, **kwargs):
        return self._get_mod()(*args, **kwargs)

    def __repr__(self):
        mod = object.__getattribute__(self, "_mod")
        if mod is None:
            return f"<LazyModule {object.__getattribute__(self, '_name')} (unloaded)>"
        return repr(mod)

def _load_genai():
    from google import genai as _g
    return _g

def _load_types():
    from google.genai import types as _t
    return _t

def _load_sd():
    import sounddevice as _s
    return _s

genai = _LazyModule("genai", _load_genai)
types = _LazyModule("types", _load_types)
sd = _LazyModule("sd", _load_sd)

def _capture_camera(*args, **kwargs):
    from actions.screen_processor import _capture_camera as fn
    return fn(*args, **kwargs)

def _capture_screen(*args, **kwargs):
    from actions.screen_processor import _capture_screen as fn
    return fn(*args, **kwargs)
from actions.system_monitor    import SystemMonitor, get_system_status
from actions.proactive         import ProactiveEngine
from actions.background_monitor import (
    add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all,
)
from core.briefing_data        import (
    fetch_briefing_data,
    load_briefing_cache,
    save_briefing_cache,
)
from core.spotify_launcher     import (
    launch_spotify_track,
    launch_spotify_early,
    is_spotify_playing,
    duck_spotify_volume,
    restore_spotify_volume,
)
from memory.config_manager     import (
    get_brief_enabled, get_media_resolution, get_proactive_audio_enabled,
    get_push_to_talk_enabled, get_thinking_enabled, get_turn_tuning, get_voice,
    get_wake_word_enabled, save_wake_word_enabled,    get_input_device, get_output_device,
)
from core                     import gemini as _gemini
from core.plugin_loader        import discover_plugins
from core                      import undo as undo_stack
from core                      import confirm as confirm_gate
from core                      import audio_devices
from core.action_loader        import discover_actions
from core.echo                 import EchoGuard
from core.viseme               import VisemeStream
from core.wake_word            import (
    WakeWordDetector, is_ready as wake_is_ready, install_and_download as wake_install,
)
from core.session_utils        import supervised, classify_live_error, extract_close_code
from core.logger               import setup_logger, get_logger, mask_sensitive

logger = get_logger("jarvis")

# Centralized tool execution timeout policy (Etapa 2D.2B)
TOOL_TIMEOUTS: dict[str, float] = {
    # Fast local queries & state (<100ms typical)
    "get_current_time": 8.0,
    "system_status": 8.0,
    "recall_memory": 8.0,
    "save_memory": 8.0,
    "manage_clap_detector": 8.0,
    "close_camera": 8.0,
    "screen_process": 12.0,
    "undo": 15.0,
    "shutdown_jarvis": 8.0,

    # OS, windows, settings & desktop control
    "open_app": 15.0,
    "window_manager": 15.0,
    "computer_settings": 15.0,
    "desktop_control": 15.0,
    "reminder": 15.0,
    "manage_monitor": 15.0,
    "video_player": 15.0,

    # Network, search, external messaging & flight queries
    "web_search": 30.0,
    "weather_report": 25.0,
    "youtube_video": 25.0,
    "send_message": 30.0,
    "game_updater": 35.0,
    "flight_finder": 35.0,
    "code_helper": 25.0,
    "file_controller": 20.0,

    # Interactive automation (browser & computer control)
    "browser_control": 45.0,
    "computer_control": 45.0,

    # Heavy multi-step AI & file processing
    "file_processor": 120.0,
    "dev_agent": 180.0,
}
DEFAULT_TOOL_TIMEOUT = 25.0

_boot_timeline: dict[str, float] = {}


def log_boot_timeline() -> None:
    """Log the boot sequence timeline with delta from process start."""
    t0 = _boot_timeline.get("start")
    if not t0:
        return
    logger.info("[BOOT_TIMELINE] Linha do tempo da inicialização:")
    order = [
        ("start", "Início"),
        ("ui_ready", "Interface pronta"),
        ("spotify_launched", "Spotify aberto"),
        ("gemini_connected", "Gemini conectado"),
        ("briefing_data_ready", "Dados do briefing prontos"),
        ("briefing_speech_start", "Primeira fala do briefing"),
        ("briefing_first_audio", "Primeiro áudio do briefing"),
        ("spotify_playing", "Música tocando"),
    ]
    for key, label in order:
        val = _boot_timeline.get(key)
        if val is not None:
            delta_s = val - t0
            logger.info(f"  [BOOT] {label:32s}: +{delta_s:.2f}s")



# How long the assistant stays awake with no user speech before it auto-sleeps
# again (wake-word mode only).
WAKE_SLEEP_TIMEOUT = 120.0   # seconds (2 minutes)

def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
# The conversation's model. A NAME, not a decision: the ladder lives in
# core/gemini.py and this is only whichever rung is currently in use, kept here
# as a module attribute because plugins read it (chat_takeover asks main for it
# so that upgrading the assistant upgrades the plugin too).
#
# It is reassigned on every connect, so a model that runs out of quota is
# stepped over and the assistant keeps talking instead of failing to start.
LIVE_MODEL          = "models/gemini-3.1-flash-live-preview"
LIVE_CONNECT_TIMEOUT = 10.0   # seconds allowed for initial connection & handshake (Etapa 2D.5.5B)
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000 
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024

# RMS below which 16-bit PCM is treated as room silence; above _LEVEL_FULL it
# reads as a full-height waveform. Tuned so ordinary speech lands mid-range and
# the bars still move for a quiet talker — language- and device-independent.
_LEVEL_FLOOR = 60.0
_LEVEL_FULL  = 2600.0


def _pcm_level(samples) -> float:
    """Map a block of int16 PCM samples to a 0.0–1.0 loudness level for the HUD
    waveform. Returns 0.0 on empty/invalid input so it can never raise."""
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return 0.0
        rms = float(np.sqrt(np.mean(x * x)))
    except Exception:
        return 0.0
    if rms <= _LEVEL_FLOOR:
        return 0.0
    return min(1.0, (rms - _LEVEL_FLOOR) / (_LEVEL_FULL - _LEVEL_FLOOR))


# ── Viseme extraction ─────────────────────────────────────────────────────────
# The avatar's mouth used to be driven by one RMS value per ~200 ms write batch,
# which is five updates a second averaged over a fifth of a second — it could
# only ever flap. These read the *shape* of each 20 ms slice straight from the
# spectrum of the audio being played, so no transcript, no forced alignment and
# no language assumption: it works the same for Turkish and English.
#
# Two numbers come out. Openness tracks the first formant — F1 climbs as the jaw
# drops, so /a/ reads open and /i/ or /u/ read closed. Width tracks the second —
# F2 is high for spread vowels (/i/, /e/) and low for rounded ones (/u/, /o/).
# Extra time beyond the device's reported output latency before the microphone
# is trusted again: covers room decay and the speaker's own settling.
_TAIL_MARGIN = 0.25

_VIS_WIN = 1024        # ~43 ms analysis window at 24 kHz: enough for formants
_VIS_HOP = 480         # 20 ms between frames, i.e. 50 shapes a second

# Delay from handing the first bytes of a reply to an already-running output
# stream to hearing them: one callback period, plus whatever the DAC adds.
_FIRST_SOUND = CHUNK_SIZE / RECEIVE_SAMPLE_RATE      # ~43 ms
# How far past the device's own buffer the mouth's timeline may drift before it
# is re-anchored. Sized to accommodate rapid burst arrivals of consecutive write batches
# (~200 ms each, up to ~1.2s total burst queue) without spurious re-anchoring.
_CURSOR_SLACK = 1.25

# Erring early is the safe direction. A viewer tolerates a mouth that moves
# slightly before the sound far better than one that moves after it — the
# broadcast limits are about 45 ms of lag against 125 ms of lead — so where
# this is uncertain it is biased to lead.


def _pcm_visemes(samples, sr: int = 24000):
    """Slice a PCM block into (level, openness, width) frames, one per 20 ms.

    Returns [] on anything unexpected — the mouth falls back to loudness-only
    articulation rather than the caller having to handle an error.
    """
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size < _VIS_WIN:
            return []
        win = np.hanning(_VIS_WIN).astype(np.float32)
        freqs = np.fft.rfftfreq(_VIS_WIN, 1.0 / sr)
        b_f1_lo = (freqs >= 150) & (freqs < 450)     # F1 of close vowels
        b_f1_hi = (freqs >= 450) & (freqs < 1100)    # F1 of open vowels
        b_f2_bk = (freqs >= 600) & (freqs < 1300)    # F2 of rounded vowels
        b_f2_fr = (freqs >= 1700) & (freqs < 3200)   # F2 of spread vowels
        b_hiss = (freqs >= 3800) & (freqs < 8000)    # fricatives

        # One frame per hop across the *whole* block. Stepping only while a full
        # window fits stopped 1024 - 480 samples short of the end, so a 200 ms
        # batch yielded 160 ms of schedule: the mouth ran out of frames before
        # the audio ran out of sound, and each batch no longer lined up with the
        # end of the one before it. Losing 20 % of every batch is most of why
        # the mouth did not track the words.
        out = []
        for start in range(0, x.size, _VIS_HOP):
            # The level gates closures, so it is measured over exactly this
            # 20 ms and never looks ahead. The spectrum needs a longer window
            # to resolve formants and may be short-filled at the very end.
            level = _pcm_level(x[start:start + _VIS_HOP])
            seg = x[start:start + _VIS_WIN]
            if seg.size < _VIS_WIN:
                seg = np.concatenate([seg, np.zeros(_VIS_WIN - seg.size,
                                                    dtype=np.float32)])
            if level <= 0.0:
                out.append((0.0, 0.0, 0.0))
                continue
            mag = np.abs(np.fft.rfft((seg - seg.mean()) * win))
            f1l, f1h = float(mag[b_f1_lo].sum()), float(mag[b_f1_hi].sum())
            f2b, f2f = float(mag[b_f2_bk].sum()), float(mag[b_f2_fr].sum())
            hiss = float(mag[b_hiss].sum())

            openness = f1h / (f1l + f1h + 1e-6)
            width = (f2f - f2b) / (f2f + f2b + 1e-6)
            # A wide-open jaw physically cannot purse, so openness damps width.
            # /a/ has a low enough F2 to read as "rounded" on the bands alone;
            # letting openness suppress the width term is what keeps an open
            # vowel from pursing.
            width *= (1.0 - openness) ** 0.8
            # Fricatives are formed with a nearly closed mouth.
            h = hiss / (f1l + f1h + f2b + f2f + hiss + 1e-6)
            openness *= 1.0 - 0.65 * min(1.0, h * 2.5)
            out.append((level,
                        float(min(1.0, max(0.0, openness))),
                        float(min(1.0, max(-1.0, width)))))
        return out
    except Exception:
        return []


def _describe_tools(declarations) -> str:
    """One line per capability, straight from the live tool declarations.

    Derived rather than written down: the action and plugin registries are
    discovered at startup, so whatever the user has installed is what the model
    is told it can do. Adding a plugin extends this by itself, and removing one
    stops the model from claiming an ability it no longer has.
    """
    lines = []
    for d in declarations or ():
        try:
            name = d.get("name") if isinstance(d, dict) else getattr(d, "name", None)
            desc = (d.get("description") if isinstance(d, dict)
                    else getattr(d, "description", "")) or ""
        except Exception:
            continue
        if not name:
            continue
        desc = " ".join(str(desc).split())
        lines.append(f"- {name}: {desc[:150]}" if desc else f"- {name}")
    return "\n".join(lines)


def _describe_limits(has_vision: bool, has_mic: bool) -> str:
    """The other half of self-knowledge: what is out of reach, and why.

    Derived from how the program is actually built, not from a list of refusals.
    A model that knows its boundaries stops improvising around them, and stating
    them as architecture rather than as rules keeps the answer honest in any
    language.
    """
    out = [
        "- Anything not listed above is outside your reach. Say so in one clause "
        "and offer the nearest thing you can actually do — never mime an action "
        "you cannot take, and never report a result you did not get.",
        "- You act on this machine only. You cannot reach the user's other "
        "devices, accounts or hardware except through the tools listed above.",
        "- You remember what is in the memory block and what has been said this "
        "session. Anything else you were told before is gone unless it was saved.",
    ]
    if has_vision:
        out.append(
            "- Your sight is not continuous. You see nothing until you call a "
            "vision tool, and then only that single frame at that moment — you "
            "cannot watch, monitor or notice something changing on screen.")
    else:
        out.append("- You have no sight at all in this build.")
    if has_mic:
        out.append(
            "- You hear nothing while the microphone is muted, and you cannot "
            "unmute it yourself.")
    return "\n".join(out)


def _render_prompt(template: str, values: dict) -> str:
    """Fill {tokens} in the prompt template.

    A plain replace rather than str.format: the file is meant to be edited by
    hand, and a stray brace in someone's own wording must never take the app
    down at startup.
    """
    out = template or ""
    for key, val in values.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are JARVIS, Tony Stark's AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

# Transcript chunks shorter than this may legitimately repeat ("evet, evet"),
# so only longer ones are treated as duplicates.
_REPEAT_MIN = 12


def _is_repeat_chunk(txt: str, buf: list) -> bool:
    """True if this transcript chunk has already been seen this turn.

    Guards against the API re-sending the tail of a response across the several
    turn_completes a tool-using turn produces.
    """
    if len(txt) < _REPEAT_MIN:
        return bool(buf) and txt == buf[-1]
    joined = " ".join(buf)
    return txt in joined

def _clean_transcript(text: str) -> str:    
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return text.strip()

TOOL_DECLARATIONS = [
    # ── Inline tools ─────────────────────────────────────────────────────────
    # These stay here (rather than in an actions/*.py TOOL dict) because their
    # handling is woven into live-session state — vision capture/injection,
    # camera stream, memory writes, the monitor engine, and shutdown. All other
    # tools live in their own action file and are auto-discovered by
    # core.action_loader (see JarvisLive.__init__).
    {
        "name": "get_current_time",
        "description": (
            "Returns the exact current local time, date, and day of the week in the user's local timezone "
            "(São Luís, America/Fortaleza, UTC-3). ALWAYS call this tool when the user asks "
            "'Que horas são?', 'que horas tem?', 'qual a hora?', 'que dia é hoje?', or asks for current time or date."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "manage_clap_detector",
        "description": (
            "Enables, disables, or configures the local acoustic clap detector (which opens JARVIS "
            "and starts morning briefing on 2 or 3 claps). "
            "Call when the user asks to turn on/off clap detection ('ative a detecção de palmas', "
            "'desative as palmas', 'ligue as palmas', 'status das palmas')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "enable | disable | toggle | status | configure"
                },
                "claps_needed": {
                    "type": "INTEGER",
                    "description": "Number of claps required (2 or 3)"
                },
                "volume_threshold": {
                    "type": "NUMBER",
                    "description": "Sensitivity / volume threshold between 0.05 and 0.95"
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "system_status",
        "description": (
            "Returns real-time system metrics: CPU usage, RAM, GPU load, CPU temperature, "
            "uptime, and process count. Use when the user asks about computer performance, "
            "temperature, memory, or resource usage."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures the screen or webcam image and lets you analyze it. "
            "MUST be called when user asks what is on screen, what you see, "
            "look at camera, analyze my screen, etc. "
            "You have NO visual ability without this tool. "
            "After the image is captured it is sent directly to you — describe what you see and answer the user's question. "
            "When using camera: the live view stays open until user says close it or calls close_camera."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "close_camera",
        "description": (
            "Closes the live camera view shown on screen. "
            "Call when the user says (in ANY language): close camera, stop camera, "
            "turn off camera, that's creepy, etc."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "manage_monitor",
        "description": (
            "Add, remove, or list background monitoring topics. "
            "JARVIS checks these topics once a day and alerts the user when there is a new development. "
            "Use 'add' when the user says 'monitor X', 'track X', 'follow X'. "
            "Use 'remove' when the user says 'stop monitoring X'. "
            "Use 'list' when the user asks what is being monitored. "
            "Do NOT add crypto, financial, or trading topics."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type":        "STRING",
                    "description": "add | remove | list",
                },
                "topic": {
                    "type":        "STRING",
                    "description": "Topic to monitor or stop monitoring (e.g. 'space exploration', 'AI news')",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop Jarvis. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "recall_memory",
        "description": (
            "Look up a fact you have stored about the user but which is NOT in "
            "the memory block of your system prompt. "
            "The prompt lists the keys it did not have room for under "
            "'[ALSO REMEMBERED]' — if the user asks about anything named there, "
            "call this FIRST. "
            "Also call it before saying you do not know something personal, and "
            "when the user asks what you remember about them (leave query empty "
            "for everything). "
            "This is a local file search: it is instant and costs nothing."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "Keyword to search for — a name, a topic, a category "
                        "(e.g. 'ayse', 'coffee', 'projects'). "
                        "Leave empty to list everything stored."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "undo",
        "description": (
            "Reverse the last change YOU made to this computer — a file you "
            "moved, renamed, created or wrote, or a setting you changed such as "
            "volume, brightness, dark mode or WiFi. "
            "Call this whenever the user says undo, revert, take it back, put it "
            "back, cancel that, or tells you that you did the wrong thing, in ANY "
            "language. "
            "Use action='list' when they ask what can be undone. "
            "This only covers your own actions — it is not the Ctrl+Z of whatever "
            "application is on screen (that is computer_settings with action 'undo')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "undo (default) — reverse the last change | list — show what can be undone",
                },
            },
            "required": [],
        },
    },
]

class _ReconnectSignal(Exception):
    """Raised inside the session TaskGroup to force a clean, voluntary reconnect
    (e.g. the user picked a new voice — the voice is fixed at connect time, so
    the session must be rebuilt).

    Carries `keep_context`: True for an ordinary rebuild, where the stored
    resumption handle is replayed and the conversation continues; False when the
    new session must genuinely start clean (see the voice-change note in
    _on_voice_change)."""

    def __init__(self, keep_context: bool = True):
        super().__init__()
        self.keep_context = keep_context


def _is_reconnect_signal(exc: BaseException) -> bool:
    """True if `exc` is a _ReconnectSignal, or a(n) (Base)ExceptionGroup that
    wraps one — TaskGroup bundles child exceptions into a group."""
    if isinstance(exc, _ReconnectSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_reconnect_signal(sub) for sub in exc.exceptions)
    return False


def _keep_context_of(exc: BaseException) -> bool:
    """Read `keep_context` off a reconnect signal, unwrapping the group the
    TaskGroup put it in. Defaults to True: an unexpected shape must not silently
    wipe the conversation."""
    if isinstance(exc, _ReconnectSignal):
        return getattr(exc, "keep_context", True)
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if _is_reconnect_signal(sub):
                return _keep_context_of(sub)
    return True


@contextlib.asynccontextmanager
async def _connect_live_session(
    client: Any,
    model: str,
    config: Any,
    timeout: float = LIVE_CONNECT_TIMEOUT,
):
    """Async context manager that wraps client.aio.live.connect() with a strict handshake timeout.

    Guarantees that the initial connection and WebSocket handshake complete within `timeout` seconds.
    Once established, the active session is yielded without any artificial lifetime limit.
    Ensures clean resource teardown via __aexit__ when the session block exits, without calling
    __aexit__ if the handshake timed out before yielding.
    """
    cm = client.aio.live.connect(model=model, config=config)
    session = None
    try:
        session = await asyncio.wait_for(cm.__aenter__(), timeout=timeout)
    except asyncio.TimeoutError:
        raise TimeoutError(f"Gemini Live connection handshake timed out after {timeout:.1f}s")

    suppressed = False
    try:
        yield session
    except BaseException:
        exc_info = sys.exc_info()
        if session is not None:
            try:
                suppressed = await cm.__aexit__(*exc_info)
            except BaseException:
                session = None
                raise
            session = None
        if not suppressed:
            raise
    else:
        if session is not None:
            await cm.__aexit__(None, None, None)
            session = None


class JarvisLive:
    def __init__(self, ui: JarvisUI, preload_offline_stt: bool = True):
        self.ui             = ui
        self._asst_name     = "JARVI    S"   # updated each session from config
        self.session              = None
        self.audio_in_queue       = None
        self.out_queue            = None
        self._loop                     = None
        self._is_speaking         = False
        self._speaking_lock       = threading.Lock()
        self._phone_active        = False   # True while phone mic is streaming; pauses PC mic
        self._pending_vision       = None    # (img_bytes, mime_type, question, angle) to inject after tool response
        self._vision_cam_active    = False   # True if camera was opened for vision → auto-close after response
        self._vision_close_pending = False   # True after vision injected; next turn_complete closes camera
        self._vision_last_time     = 0.0     # monotonic time of last screen_process call (cooldown guard)
        self._vision_busy          = False   # True while a vision capture/inject cycle is in flight
        self._interrupted          = False   # True while draining audio after user interrupt
        self._tool_in_flight       = False   # True while a function tool call is executing
        # Transcript-driven mouth shapes for the avatar. Fed from the receive
        # loop as words arrive, drained by the playback loop against the audio.
        self._visemes              = VisemeStream()
        self._last_out_logged      = ""      # de-dupes a re-sent transcript tail
        # Push-to-talk
        self._ptt_enabled          = False
        self._ptt_held             = False
        self._ptt                  = None    # core.hotkey.PushToTalk
        self._emergency_hotkey     = None    # core.hotkey.EmergencyStopHotkey
        self._out_level            = 0.0     # level of the audio being played right now
        self._echo                 = EchoGuard()
        # `stream.write()` returns when the buffer accepts the audio, not when the
        # speaker has finished with it, so sound is still in the room after the
        # speaking flag drops. Streaming the microphone during that gap is how an
        # assistant ends up answering itself. Measured from the device rather than
        # guessed; see _play_audio.
        self._out_latency          = 0.20    # seconds, replaced with the real value
        self._tail_until           = 0.0     # monotonic time the echo tail expires
        # Wall-clock time at which the audio written next will begin to sound.
        # The mouth is scheduled against this, never against "now": batches are
        # handed to the device far faster than they play, so "now" ran the lips
        # ahead of the words and cut every schedule short. 0 = nothing playing.
        self._play_cursor          = 0.0
        self.ui.on_push_to_talk   = self.set_push_to_talk
        self.ui.ptt_hold          = self._on_ptt
        self.ui.on_text_command   = self._on_text_command
        self.ui.on_remote_clicked = self._make_remote_key
        self.ui.on_interrupt      = self.interrupt
        self.ui.on_voice_change   = self._on_voice_change     # voice picker → rebuild session
        self.ui.on_audio_device_change = self._on_audio_device_change
        self._reconnect_event: asyncio.Event | None = None
        self._reconnect_keep = True   # False → next rebuild drops the resumption handle

        # ── Session resumption ─────────────────────────────────────────
        # The server issues a resumption handle every few seconds and reissues
        # it as the conversation moves on. Before this, session_resumption was
        # switched ON in the config and the update was never read, so the handle
        # was thrown away and EVERY reconnect — a dropped packet, a voice change,
        # switching microphone — started an empty session. "Unlimited sessions"
        # leaked through exactly this hole.
        #
        # Deliberately in RAM only, never written to disk. Persisting it would
        # make a fresh launch continue yesterday's conversation, which sounds
        # appealing but breaks the session-summary flow: _save_session_summary
        # runs at shutdown and the morning briefing pops it the next day. A
        # conversation that never ends never produces a summary, and the
        # "yesterday we talked about…" line silently disappears.
        self._resume_handle: str | None = None
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard     = None
        self._briefing_sent    = False          # morning briefing fires once per process
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._session_log: list[str] = []          # conversation turns for end-of-session summary
        self._goaway_received: bool = False
        self._goaway_task: asyncio.Task | None = None

        self._enhanced_live = True  # proactive audio; auto-disabled if the server rejects it
        self._tuned_live    = True  # turn-taking / media / thinking knobs; same fallback

        _base_dir = Path(__file__).resolve().parent
        _inline_names = {t["name"] for t in TOOL_DECLARATIONS}

        # File-backed tools: every actions/*.py with a TOOL dict, discovered the
        # same way plugins are. Reserved names = the inline tools above, so an
        # action can never shadow one.
        self._action_registry = discover_actions(
            actions_dir=_base_dir / "actions",
            reserved_names=_inline_names,
            logger=lambda msg: print(f"[Actions] {msg}"),
        )

        # Plugins must not collide with either an inline tool or a discovered action.
        _core_names = _inline_names | self._action_registry.names()
        self._plugin_registry = discover_plugins(
            plugins_dir=_base_dir / "plugins",
            core_tool_names=_core_names,
            # Console gets the full boot transcript; the activity log gets only
            # what the user has to know about. Every plugin loading correctly is
            # the expected case and does not belong in their conversation.
            logger=lambda msg: print(f"[Plugins] {msg}"),
            notify=lambda msg: self.ui.write_log(f"SYS: {msg}"),
        )
        self.ui.get_plugins = self._plugin_registry.list_for_ui
        self.ui.get_plugin_settings = self._plugin_registry.settings_schemas  # ⚙ settings tab
        self.ui.request_say = self.plugin_say   # plugins: mid-task speech channel

        # ── Wake word ────────────────────────────────────────────────────────
        # _awake gates the mic (see _listen_audio) and the background speakers.
        # It is True whenever wake word is OFF, so default behaviour is unchanged.
        self._wake_enabled     = get_wake_word_enabled()
        self._awake            = not self._wake_enabled
        self._wake_detector: WakeWordDetector | None = None
        self._wake_sleep_timeout = WAKE_SLEEP_TIMEOUT

        # Restore the saved push-to-talk preference. Doing it here rather than
        # in __init__ means the hotkey thread only exists once there is a
        # session to talk to.
        if get_push_to_talk_enabled():
            try:
                self.set_push_to_talk(True)
            except Exception as e:
                print(f"[JARVIS] ⚠ Push-to-talk unavailable: {e}")
        # UI control surface for the Wake Word settings section.
        self.ui.wake_is_ready    = wake_is_ready          # () -> bool
        self.ui.wake_get_state   = self._wake_state       # () -> dict
        self.ui.on_wake_toggle   = self._ui_wake_toggle   # (enable: bool) -> str
        self.ui.on_wake_manual   = self._ui_wake_manual   # () -> toggle awake/asleep
        self.ui.on_wake_install  = self._ui_wake_install  # () -> (ok, msg)

        # ── Local stop detector (offline speech interruption during assistant speech) ──
        self._spk_stream = None
        self._mic_stream = None
        self._mic_task = None
        self._mic_reload_event = None
        self._shutdown_event = None
        self._current_speaking_text = ""
        self._stop_detector = None
        try:
            from core.stop_detector import LocalStopDetector
            self._stop_detector = LocalStopDetector(
                on_stop=self._on_local_stop_detected,
                is_self_speaking_fn=lambda: (self._is_speaking, getattr(self, "_current_speaking_text", "")),
            )
            self._stop_detector.start()
            try:
                from core.diagnostics import start_diagnostics_monitor
                start_diagnostics_monitor(self._stop_detector)
            except Exception:
                pass
        except Exception as e:
            print(f"[JARVIS] LocalStopDetector disabled: {e}")

        # ── Local clap detector (offline 2/3 claps activation) ──
        self._clap_detector = None
        try:
            from core.clap_detector import ClapDetector, ClapConfig
            from memory.config_manager import get_clap_detector_enabled, get_clap_config
            _c_cfg = get_clap_config()
            clap_conf = ClapConfig(
                claps_needed=_c_cfg.get("claps_needed", 2),
                volume_threshold=_c_cfg.get("volume_threshold", 0.28),
                min_interval_ms=_c_cfg.get("min_interval_ms", 140.0),
                max_interval_ms=_c_cfg.get("max_interval_ms", 850.0),
                cooldown_s=_c_cfg.get("cooldown_s", 3.0),
                enabled=get_clap_detector_enabled(),
            )
            self._clap_detector = ClapDetector(
                on_activate=self._on_clap_detected,
                is_self_speaking_fn=lambda: getattr(self, "_is_speaking", False) or getattr(self, "_streaming_audio", False),
                config=clap_conf,
                on_status_change=self._on_clap_status_changed,
            )
            # Start background processing worker; audio frames are fed directly from the persistent mic stream in _raw_audio_callback (G5)
            self._clap_detector.start()
            self.ui.on_clap_toggle = self._toggle_clap_detector
            self.ui.set_clap_status(self._clap_detector.enabled, self._clap_detector.is_healthy())
        except Exception as e:
            print(f"[JARVIS] ClapDetector disabled: {e}")

        # ── Connectivity Monitor (Network, Internet, and AI state) ──
        self._connectivity_monitor = None
        self._network_restored_event = None
        self._max_conn_backoff = 16
        self._initial_conn_backoff = 2
        self._conn_backoff = 0
        self._is_online = True
        try:
            from core.connectivity_monitor import ConnectivityMonitor, ConnectivityState
            self._connectivity_monitor = ConnectivityMonitor(
                check_interval=3.5,
                required_confirmations=2,
                on_state_change=self._on_connectivity_changed,
                on_speak=lambda text: self.speak_offline(text),
                on_log=lambda text: self.ui.write_log(text),
            )
            self._connectivity_monitor.start()
        except Exception as e:
            print(f"[JARVIS] ConnectivityMonitor disabled: {e}")

        # ── Offline Voice Recognition & Intent Routing Engine ──
        self._offline_stt = None
        self._offline_intent_router = None
        self._speech_accumulator = None
        self._offline_speech_queue = asyncio.Queue(maxsize=2)
        self._offline_worker_task = None
        try:
            from core.offline_stt import OfflineSTT
            from core.offline_intent_router import OfflineIntentRouter
            from core.offline_speech_accumulator import OfflineSpeechAccumulator

            self._offline_stt = OfflineSTT(model_size="base")
            self._offline_intent_router = OfflineIntentRouter()
            self._speech_accumulator = OfflineSpeechAccumulator()
            if preload_offline_stt and os.environ.get("PYTEST_CURRENT_TEST") is None:
                stop_warm_ev = getattr(self._stop_detector, "warmup_event", None) if self._stop_detector else None
                self._offline_stt.warmup_in_background(wait_event=stop_warm_ev, wait_timeout=15.0)
        except Exception as e:
            logger.debug(f"[JARVIS] Offline voice components init error: {e}")

        # Persistent SAPI5 TTS Worker for low-latency offline speech synthesis
        self._sapi5_worker = None
        if preload_offline_stt and sys.platform == "win32" and os.environ.get("PYTEST_CURRENT_TEST") is None:
            try:
                from core.persistent_sapi5_worker import PersistentSAPI5Worker
                self._sapi5_worker = PersistentSAPI5Worker(auto_start=True)
            except Exception as e:
                logger.debug(f"[JARVIS] Persistent SAPI5 worker init error: {e}")

        # Latency tracking across pipeline stages (speech end -> STT -> AI -> first audio)
        self._turn_t0_speech_end = None
        self._turn_t1_transcription = None
        self._turn_t2_ai_response = None
        self._turn_t3_first_audio = None
        self._last_speech_time = 0.0
        self._user_speech_active = False
        self.routine_host = self._init_routine_host()

    def _routine_hook(self, method: str, *a, **k):
        h = getattr(self, "routine_host", None)
        if h and hasattr(h, method):
            try: return getattr(h, method)(*a, **k)
            except Exception as e: logger.warning(f"Routine host {method} error: {e}")

    def _init_routine_host(self) -> Any:
        try:
            if not Path("config/routines_config.json").is_file(): return None
            from core.routine_host import RoutineHostManager; import core.confirm as confirm
            return RoutineHostManager.create_from_config(
                tool_executor=self._execute_routine_tool, confirm_fn=confirm.request,
                is_speech_in_progress=lambda: getattr(self, "_is_speaking", False) or getattr(self, "_streaming_audio", False),
                is_tool_in_flight=lambda: getattr(self, "_tool_in_flight", False),
                is_session_connected=lambda: getattr(self, "session", None) is not None,
                is_online=lambda: getattr(self, "_is_online", True),
            )
        except Exception as e:
            logger.warning(f"Routine host init failed: {e}")
            return None

    async def _execute_routine_tool(self, name: str, args: dict) -> Any:
        if self._action_registry.has(name):
            return await asyncio.to_thread(self._action_registry.run, name, args, {"player": self.ui, "speak": lambda *a, **k: None})
        if name == "get_current_time": from core.time_utils import get_current_time_speech; return get_current_time_speech()
        if name == "system_status": return await asyncio.to_thread(get_system_status)
        if name == "recall_memory": return search_memory(args.get("query", ""), limit=8)
        return f"Unknown tool: {name}"

    # ── Wake word: state machine ─────────────────────────────────────────────

    def _wake_state(self) -> dict:
        # A loaded, running detector is definitively ready; otherwise fall back
        # to the cheap on-disk model-file check (no Model construction).
        ready = bool(self._wake_detector and self._wake_detector.ready) or wake_is_ready()
        return {"enabled": self._wake_enabled, "awake": self._awake, "ready": ready}

    def _ensure_wake_detector(self) -> bool:
        """Load the detector once (model loads on first start). Idempotent."""
        if self._wake_detector is None:
            self._wake_detector = WakeWordDetector(
                on_detect=self._on_wake_detected,
                logger=lambda m: print(f"[Wake] {m}"),
                notify=lambda m: self.ui.write_log(f"SYS: {m}"),
            )
        if not self._wake_detector.ready:
            return self._wake_detector.start()
        return True

    def _on_wake_detected(self) -> None:
        """Called from the detector thread when 'Hey Jarvis' is heard."""
        self.wake(reason="wake word")

    def wake(self, reason: str = "wake word") -> None:
        if self._awake:
            return
        self._awake = True
        self._last_user_speech = time.monotonic()   # start the auto-sleep clock now
        if not self.ui.muted:
            self.ui.set_state("LISTENING")
        self.ui.write_log(f"SYS: Awake — {reason}.")

    def sleep(self, reason: str = "timeout") -> None:
        if not self._awake:
            return
        self._awake = False
        self.set_speaking(False)
        self.ui.set_state("SLEEPING")
        self.ui.write_log(f"SYS: Sleeping — {reason}. Say 'Hey Jarvis' to wake me.")

    async def _run_sleep_watch(self) -> None:
        """Auto-sleep after the configured silence window (wake-word mode only)."""
        while True:
            await asyncio.sleep(5)
            if not self._wake_enabled or not self._awake:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue
            if (time.monotonic() - self._last_user_speech) > self._wake_sleep_timeout:
                self.sleep(reason="no speech for 2 minutes")

    # ── Wake word: UI callbacks (called from the Qt thread) ──────────────────

    def _ui_wake_toggle(self, enable: bool) -> str:
        """Enable/disable wake word from the settings UI. Returns a status token:
        'enabled' | 'disabled' | 'need_download'."""
        if enable:
            if not wake_is_ready():
                return "need_download"
            self._wake_enabled = True
            save_wake_word_enabled(True)
            self._ensure_wake_detector()
            self.sleep(reason="wake word enabled")
            return "enabled"
        else:
            self._wake_enabled = False
            save_wake_word_enabled(False)
            self.wake(reason="wake word disabled")
            return "disabled"

    def _ui_wake_manual(self) -> None:
        """Manual sleep/wake button in the UI."""
        if not self._wake_enabled:
            return
        if self._awake:
            self.sleep(reason="you tapped sleep")
        else:
            self.wake(reason="you tapped wake")

    def _ui_wake_install(self) -> tuple[bool, str]:
        """Download openwakeword + the model (runs in a UI worker thread)."""
        # Triggered by the user pressing the button, so its progress is exactly
        # what they are waiting to see.
        return wake_install(logger=lambda m: print(f"[Wake] {m}"),
                            notify=lambda m: self.ui.write_log(f"SYS: {m}"))

    def plugin_say(self, instruction: str) -> None:
        """
        Thread-safe speech channel for plugins: lets a plugin ask JARVIS to
        say something short WHILE its run() is still executing (plugins block
        their executor thread, so they can't speak through the tool response
        until they finish). The instruction is injected into the Live session
        exactly like a proactive check-in; Gemini phrases it naturally in the
        user's language. Silently a no-op when no session is connected.
        """
        loop = getattr(self, "_loop", None)
        if not loop or not self.session:
            return

        async def _say():
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": instruction}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[PluginSay] {e}")

        try:
            asyncio.run_coroutine_threadsafe(_say(), loop)
        except Exception as e:
            print(f"[PluginSay] {e}")

    def request_reconnect(self, keep_context: bool = True, reason: str = ""):
        """Thread-safe: ask the run loop to tear down and rebuild the Live
        session. Called from the Qt thread. No-op until the async loop and
        reconnect event exist.

        `keep_context=False` drops the resumption handle so the new session
        starts empty — only for changes the server cannot apply to a resumed
        session."""
        loop = getattr(self, "_loop", None)
        ev   = self._reconnect_event
        self._reconnect_keep   = keep_context
        self._reconnect_reason = reason
        if loop and ev is not None:
            loop.call_soon_threadsafe(ev.set)

    def _on_voice_change(self):
        """Voice picker applied.

        The voice is baked into the session at connect time, so a rebuild is
        required. It is rebuilt WITHOUT the resumption handle on purpose:
        resuming restores the server's own session state, and the safe reading
        is that it restores the voice with it — which would make the picker
        appear to do nothing. Losing context here is acceptable because changing
        voice is a deliberate, rare act; losing it on a dropped packet was not."""
        self.request_reconnect(keep_context=False, reason="new voice")

    def _on_audio_device_change(self):
        """Microphone or speaker changed. Both streams are re-opened with the
        new hardware settings while conversation state is kept."""
        ev = getattr(self, "_mic_reload_event", None)
        loop = getattr(self, "_loop", None)
        if ev is not None and loop and not loop.is_closed():
            loop.call_soon_threadsafe(ev.set)
        self.request_reconnect(keep_context=True, reason="audio device")

    async def _watch_reconnect(self):
        """Session-scoped task: when a voluntary reconnect is requested, raise a
        signal that unwinds the TaskGroup so the run loop rebuilds the session."""
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
        keep   = self._reconnect_keep
        reason = getattr(self, "_reconnect_reason", "") or "settings"
        self.ui.write_log(
            f"SYS: Applying {reason} — reconnecting"
            + ("..." if keep else " (starting a fresh conversation)...")
        )
        raise _ReconnectSignal(keep_context=keep)

    def _make_remote_key(self):
        """Called from Qt main thread when user presses Remote Control."""
        if self._dashboard is None:
            self.ui.write_log(
                "SYS: Dashboard unavailable. "
                "Run: pip install fastapi \"uvicorn[standard]\" cryptography"
            )
            return None
        key    = self._dashboard.new_key()
        url    = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _on_text_command(self, text: str):
        if not self._loop or not self.session:
            return
        # Respect wake-word sleep: a typed command must not be answered while
        # asleep either (the sleep gate is not just for the mic). Wake first with
        # "Hey Jarvis" or the WAKE NOW button.
        if self._wake_enabled and not self._awake:
            self.ui.write_log("SYS: I'm asleep — say 'Hey Jarvis' or tap WAKE NOW first.")
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def _tail_active(self) -> bool:
        """True while the speakers may still be finishing our last sentence."""
        return time.monotonic() < self._tail_until

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self._tail_until = 0.0
            threading.Thread(target=duck_spotify_volume, daemon=True).start()
        else:
            # Hold the guard open across the device's own output latency plus a
            # margin for the room. The microphone is NOT muted during it — the
            # guard still lets a genuine reply through, so answering instantly
            # still works. Only our own echo is dropped.
            try:
                out_lat = float(self._out_latency or 0.0)
            except (TypeError, ValueError):
                out_lat = 0.20
            self._tail_until = time.monotonic() + max(0.0, out_lat) + _TAIL_MARGIN
            threading.Thread(target=restore_spotify_volume, daemon=True).start()
        if not value:
            # The echo history is deliberately NOT cleared here: the tail above
            # still needs it to recognise our own voice. It is dropped when the
            # tail expires. What the guard learned about the room always stays.
            self._out_level = 0.0
        if value:
            self.ui.set_state("SPEAKING")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def set_push_to_talk(self, enabled: bool) -> str:
        """Turn hold-to-talk on or off. Returns the scope actually achieved."""
        from core.hotkey import PushToTalk

        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"

        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        # A window-scoped chord is a real limitation, not a detail — say it once
        # in the log so nobody wonders why it does nothing while another app is
        # focused. Reporting it must never be able to undo the thing it reports.
        try:
            self.ui.write_log(
                f"SYS: Push-to-talk on — hold {self._ptt.label}"
                + ("." if scope == "global"
                   else " (works while this window is focused)."))
        except Exception:
            pass
        return scope

    def _on_ptt(self, held: bool) -> None:
        """Chord pressed or released — may arrive on the hotkey thread."""
        self._ptt_held = held
        if held:
            # Holding the key is also a way to wake it, so push-to-talk works
            # without having to say the wake word first.
            if self._wake_enabled and not self._awake:
                self._awake = True
                self._last_user_speech = time.monotonic()
        try:
            self.ui.set_state("LISTENING" if held else "SLEEPING")
        except Exception:
            pass

    def interrupt(self) -> None:
        """Stop JARVIS mid-speech: drain queued audio, abort speaker buffer, and open mic immediately."""
        self._interrupted = True
        q = self.audio_in_queue
        if q:
            drained = 0
            while True:
                try:
                    q.get_nowait()
                    drained += 1
                except Exception:
                    break
            if drained:
                print(f"[JARVIS] ✋ Interrupted — {drained} audio chunks discarded")

        # Abort sound hardware playback immediately to silence speakers in 0ms
        if hasattr(self, "_spk_stream") and self._spk_stream:
            try:
                self._spk_stream.abort()
                try:
                    self._spk_stream.start()
                except Exception:
                    pass
            except Exception:
                pass

        # Stop any video or media playback in UI immediately
        if hasattr(self, "ui") and self.ui:
            try:
                self.ui.stop_video()
            except Exception:
                pass

        # Abort offline SAPI5 speech immediately on barge-in / stop
        if hasattr(self, "_sapi5_worker") and self._sapi5_worker:
            try:
                self._sapi5_worker.abort()
            except Exception:
                pass
        else:
            try:
                from core.persistent_sapi5_worker import get_sapi5_worker
                worker = get_sapi5_worker()
                if worker and worker.is_ready:
                    worker.abort()
            except Exception:
                pass

        self.set_speaking(False)
        self._current_speaking_text = ""
        # The words we were about to mouth are never going to be spoken now.
        self._visemes.reset()
        if hasattr(self, "ui") and self.ui:
            try:
                if hasattr(self.ui, "clear_visemes"):
                    self.ui.clear_visemes()
            except Exception:
                pass
        self._play_cursor = 0.0
        self._user_speech_active = False
        self._turn_t0_speech_end = None
        self._turn_t1_transcription = None
        self._turn_t2_ai_response = None
        self._turn_t3_first_audio = None
        self._last_speech_time = 0.0
        if self._turn_done_event:
            self._turn_done_event.clear()
        try:
            self.ui.write_log("SYS: Interrompido — pronto para ouvir.")
        except Exception:
            pass

    def _on_local_stop_detected(self, text: str) -> None:
        """Triggered immediately by LocalStopDetector upon local voice recognition."""
        from core.semantic_intent import classify_voice_intent, VoiceIntentType
        intent_res = classify_voice_intent(text)
        print(f"[JARVIS] 🛑 Local voice stop detected: '{text}' (intent: {intent_res.intent_type.value})")

        if intent_res.intent_type == VoiceIntentType.EMERGENCY_STOP:
            # Emergency stop: halt everything (speech + all tasks)
            task_manager.stop_all(reason=f"Voz local: '{text}'")
            self.interrupt()
            self._routine_hook("emergency_stop", reason="voice_stop")
            log_msg = "SYS: Parada geral de emergência por voz."
        elif intent_res.intent_type in (VoiceIntentType.TASK_CANCEL, VoiceIntentType.SPEECH_INTERRUPT):
            # Cancel active task specifically (without cancelling unrelated background tasks)
            task_manager.cancel_active_task(reason=f"Voz local: '{text}'")
            # Always silence speech immediately
            self.interrupt()
            if intent_res.intent_type == VoiceIntentType.TASK_CANCEL:
                log_msg = "SYS: Tarefa cancelada por voz."
            else:
                log_msg = "SYS: Fala interrompida por voz."
        else:
            task_manager.cancel_active_task(reason=f"Voz local: '{text}'")
            self.interrupt()
            log_msg = "SYS: Interrupção por voz."

        try:
            from core.diagnostics import log_diagnostics
            log_diagnostics(reason=f"local_voice_stop_{intent_res.intent_type.value}")
        except Exception:
            pass
        try:
            self.ui.write_log(log_msg)
        except Exception:
            pass

    def _on_emergency_stop(self) -> None:
        """Emergency cancellation chord triggered — works completely without AI."""
        print("[JARVIS] 🛑 Emergency stop chord triggered!")
        task_manager.stop_all(reason="Atalho de emergência (Ctrl+Shift+X)")
        self.interrupt()
        self._routine_hook("emergency_stop", reason="emergency_hotkey_stop")
        try:
            from core.diagnostics import log_diagnostics
            log_diagnostics(reason="emergency_hotkey_stop")
        except Exception:
            pass
        try:
            self.ui.write_log("SYS: Parada de emergência ativada pelo teclado (sem IA).")
        except Exception:
            pass

    def _toggle_clap_detector(self):
        if hasattr(self, "_clap_detector") and self._clap_detector:
            new_st = self._clap_detector.toggle()
            from memory.config_manager import save_clap_detector_enabled
            save_clap_detector_enabled(new_st)
            self.ui.set_clap_status(new_st, self._clap_detector.is_healthy())
            self.ui.write_log(f"SYS: Detecção de palmas {'ativada' if new_st else 'desativada'}.")

    def _on_clap_detected(self):
        print("[JARVIS] 👏 Palmas detectadas! Ativando JARVIS e briefing...")
        self.ui.write_log("SYS: Palmas detectadas! Ativando JARVIS...")
        if hasattr(self.ui, "restore_window"):
            try:
                self.ui.restore_window()
            except Exception:
                pass
        if hasattr(self, "_loop") and self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._handle_clap_activation(), self._loop)

    async def _handle_clap_activation(self):
        try:
            if hasattr(self.ui, "restore_window"):
                self.ui.restore_window()
            elif hasattr(self.ui, "_win") and self.ui._win:
                self.ui._win.activateWindow()
                self.ui._win.raise_()
        except Exception:
            pass
        if not self._is_speaking and self.session:
            await self._send_startup_briefing()

    def _on_clap_status_changed(self, enabled: bool, healthy: bool):
        if hasattr(self, "ui") and hasattr(self.ui, "set_clap_status"):
            self.ui.set_clap_status(enabled, healthy)

    def speak_offline(self, text: str):
        """Speak internal alerts using offline native TTS or visual alert, NEVER injecting into Gemini Live."""
        try:
            from core.connectivity_monitor import speak_offline_native
            speak_offline_native(text, blocking=False)
        except Exception as e:
            logger.debug(f"speak_offline error: {e}")

    def _on_connectivity_changed(self, old_state, new_state):
        from core.connectivity_monitor import ConnectivityState
        self._is_online = (new_state == ConnectivityState.ONLINE)
        if new_state == ConnectivityState.ONLINE and old_state != ConnectivityState.ONLINE:
            self._handle_connection_restored()
            # Wake up the reconnect loop immediately if it is waiting in backoff sleep
            ev = getattr(self, "_network_restored_event", None)
            loop = getattr(self, "_loop", None)
            if ev is not None and loop and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(ev.set)
                except RuntimeError:
                    pass

    def _handle_connection_restored(self):
        # Reset and drain offline speech accumulator and queue to avoid duplicate processing
        if hasattr(self, "_speech_accumulator") and self._speech_accumulator:
            self._speech_accumulator.reset()
        q = getattr(self, "_offline_speech_queue", None)
        if q is not None:
            while not q.empty():
                try:
                    q.get_nowait()
                except Exception:
                    break

        from core.task_persistence import load_persisted_task
        from core.offline_policy import resume_persisted_task
        task_data = load_persisted_task()
        if task_data and task_data.get("status") in ("PAUSED_OFFLINE", "RUNNING"):
            self.ui.write_log("SYS: Retomando tarefas pausadas com verificação de segurança...")
            res = resume_persisted_task(task_data, is_online=True)
            if res.get("blocked_messages"):
                self.ui.write_log("AVISO: Reenvio de mensagem pendente retido por segurança.")
                self.speak_offline("A conexão voltou. A mensagem pendente não foi reenviada para evitar duplicidade. Deseja enviá-la?")

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        # Load customization from config
        try:
            _cfg = json.loads(open(API_CONFIG_PATH, encoding="utf-8").read())
            self._asst_name = (_cfg.get("assistant_name") or "JARVIS").strip()
            _user_name = (_cfg.get("user_name") or "").strip()
        except Exception:
            self._asst_name = "JARVIS"
            _user_name = ""

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        from core.time_utils import get_time_prompt_context
        time_ctx = get_time_prompt_context()

        # Identity injection — overrides any hardcoded name in prompt.txt
        # Address form is a property of the language being spoken, so it is
        # stated as a principle rather than a two-language lookup — the model
        # already knows the respectful register of whatever language it is in.
        _addr = (f"ADDRESS: Always call the user '{_user_name}'."
                 if _user_name
                 else 'ADDRESS: Address the user with the ordinary respectful form '
                      'for a superior in the language you are currently speaking — '
                      '"sir" in English, its everyday equivalent in any other '
                      'language. Never an archaic or aristocratic form, and never '
                      'the form from a different language than the one you are '
                      'speaking in this sentence.')
        identity_ctx = (
            f"[IDENTITY]\n"
            f"Your name is {self._asst_name}. "
            f"Always refer to yourself as {self._asst_name}.\n"
            f"{_addr}\n\n"
        )

        # Everything the model is told about *itself* is derived here, not
        # written into prompt.txt: the name comes from config, the platform from
        # the host, the capability list from the registries that were just
        # discovered. Rename the assistant, add a plugin or move to another OS
        # and this follows without anyone editing a prompt.
        _all_decls = (TOOL_DECLARATIONS
                      + self._action_registry.get_tool_declarations()
                      + self._plugin_registry.get_tool_declarations())
        _names = {(d.get("name") if isinstance(d, dict) else getattr(d, "name", ""))
                  for d in _all_decls}
        sys_prompt = _render_prompt(sys_prompt, {
            "assistant_name": self._asst_name,
            "platform": f"{_platform.system()} {_platform.release()}".strip(),
            "capabilities": _describe_tools(_all_decls),
            "limits": _describe_limits(
                has_vision="screen_process" in _names,
                has_mic=True,
            ),
        })

        brevity_ctx = (
            "[VOICE BREVITY & SPEED]\n"
            "Keep spoken responses extremely concise, direct, and fast: 1 to 2 short sentences (under 25 words).\n"
            "Answer immediately without conversational fluff, polite filler, or unasked follow-ups.\n"
            "Exception: When explicitly asked to count (e.g. 'conte de 1 até 50'), recite, list, or narrate, "
            "speak the requested count or content in full without truncation.\n\n"
        )

        parts = [time_ctx, identity_ctx, brevity_ctx]
        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)

        cfg = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": _all_decls}],
            # Asks the server to issue session-resumption handles. Enabled but
            # NOT yet used: no handle is captured from the resumption update and
            # none is passed back here, so a reconnect starts a fresh session
            # rather than continuing the old one. Left on because the handles
            # cost nothing and are the prerequisite for doing it properly.
            # Hand back the handle captured from the last session_resumption
            # update. `handle=None` is exactly the old behaviour (ask for
            # handles, start fresh), so the first connect of a run is unchanged.
            session_resumption=types.SessionResumptionConfig(
                handle=self._resume_handle
            ),
            # Sliding-window compression: session never dies from a full context
            # window — JARVIS can stay in one conversation for hours
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            ),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=get_voice()
                    )
                )
            ),
        )
        if self._enhanced_live:
            # Proactive audio: JARVIS stays silent when speech isn't addressed
            # to it (background chatter, talking to someone else in the room).
            # (Affective dialog was dropped: gemini-3.1-flash-live does not
            #  support it, and it never reliably detected tone in practice.
            #  To restore it on a 2.5 native-audio model, add back:
            #  cfg["enable_affective_dialog"] = True )
            if get_proactive_audio_enabled():
                cfg["proactivity"] = types.ProactivityConfig(proactive_audio=True)

        if self._tuned_live:
            cfg.update(self._tuning_config())

        return types.LiveConnectConfig(**cfg)

    def _tuning_config(self) -> dict:
        """The optional knobs, kept apart so one bad field can be dropped wholesale.

        Every one of these is a preview-API field. If a future model release
        stops accepting any of them the connection fails at setup, so the run
        loop turns `_tuned_live` off and reconnects on the plain config rather
        than leaving the user with an assistant that will not start.
        """
        out: dict = {}

        # How long the server waits through a pause before deciding your turn is
        # over. This — not the size of the prompt — is what most of the delay
        # before a reply actually is, and the default has to suit everybody, so
        # it is necessarily cautious.
        turn = get_turn_tuning()
        if turn.get("enabled", True):
            detect = types.AutomaticActivityDetection(
                silence_duration_ms=turn["silence_ms"],
                prefix_padding_ms=turn["prefix_ms"],
            )
            if turn["end_sensitivity"] == "high":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_HIGH
            elif turn["end_sensitivity"] == "low":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_LOW
            if turn["start_sensitivity"] == "high":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_HIGH
            elif turn["start_sensitivity"] == "low":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_LOW
            out["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=detect)

        # Screenshots and camera frames are tokenised at this resolution and then
        # stay in the session's context. 'medium' keeps on-screen text legible
        # for a fraction of a full-resolution frame.
        res = get_media_resolution()
        if res != "default":
            out["media_resolution"] = {
                "low":    types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
                "high":   types.MediaResolution.MEDIA_RESOLUTION_HIGH,
            }[res]

        # Thinking is left at the server default deliberately. Forcing the budget
        # to zero was measured on gemini-3.1-flash-live over interleaved trials
        # and did not make the first word arrive sooner — this model does not
        # appear to deliberate on the Live path, so pinning the field only adds a
        # way for a future release to behave differently. Set "thinking_enabled"
        # in config/api_keys.json to true to let it reason instead.
        if get_thinking_enabled():
            out["thinking_config"] = types.ThinkingConfig(thinking_budget=-1)

        return out

    def _find_tool_parameters_schema(self, name: str) -> dict | None:
        for decl in TOOL_DECLARATIONS:
            if isinstance(decl, dict) and decl.get("name") == name:
                return decl.get("parameters")
        if hasattr(self, "_action_registry"):
            for decl in self._action_registry.get_tool_declarations():
                if isinstance(decl, dict) and decl.get("name") == name:
                    return decl.get("parameters")
        if hasattr(self, "_plugin_registry"):
            for decl in self._plugin_registry.get_tool_declarations():
                if isinstance(decl, dict) and decl.get("name") == name:
                    return decl.get("parameters")
        return None

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        print(f"[JARVIS] 🔧 {name}  {args}")
        self.ui.set_state("THINKING")

        t_tool_start = time.monotonic()
        task = task_manager.create_task(name=name, steps=[f"execute_{name}"])
        task.start()

        # Offline policy check: allow verifiable local actions, pause network actions safely
        try:
            from core.offline_policy import evaluate_step_offline
            is_online = getattr(self, "_is_online", True)
            if hasattr(self, "_connectivity_monitor") and self._connectivity_monitor:
                is_online = self._connectivity_monitor.is_online

            allowed, reason = evaluate_step_offline(name, args, is_online=is_online)
            if not allowed:
                self.ui.write_log(f"OFFLINE: {reason}")
                result = f"[MODO OFFLINE SEGURO] {reason}"
                task.partial(result)
                task_manager.clear_active_task(task.id)
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
                return types.FunctionResponse(
                    id=fc.id,
                    name=name,
                    response={"result": result},
                )
        except Exception as e:
            logger.debug(f"Offline policy check error: {e}")

        schema = self._find_tool_parameters_schema(name)
        if schema:
            is_valid, err_msg = payload_guard.validate_tool_args(name, args, schema)
            if not is_valid:
                print(f"[JARVIS] ❌ Rejected tool '{name}' due to invalid arguments: {err_msg}")
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
                return types.FunctionResponse(
                    id=fc.id,
                    name=name,
                    response={"result": err_msg},
                )


        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        timeout_s = TOOL_TIMEOUTS.get(name, DEFAULT_TOOL_TIMEOUT)

        async def _dispatch_tool() -> str:
            if name == "recall_memory":
                # Local file search: no network, no second model. Kept out of
                # the executor deliberately — it is a dictionary scan over a few
                # hundred short strings, and a thread hop would cost more than
                # the work itself.
                return search_memory(args.get("query", ""), limit=8)

            elif name == "manage_clap_detector":
                act = str(args.get("action", "")).lower().strip()
                if not hasattr(self, "_clap_detector") or self._clap_detector is None:
                    return "Detector de palmas não está disponível nesta máquina."
                elif act == "enable":
                    self._clap_detector.set_enabled(True)
                    from memory.config_manager import save_clap_detector_enabled
                    save_clap_detector_enabled(True)
                    self.ui.set_clap_status(True, self._clap_detector.is_healthy())
                    return "Detecção de palmas ativada. Duas palmas abrirão o JARVIS."
                elif act == "disable":
                    self._clap_detector.set_enabled(False)
                    from memory.config_manager import save_clap_detector_enabled
                    save_clap_detector_enabled(False)
                    self.ui.set_clap_status(False, self._clap_detector.is_healthy())
                    return "Detecção de palmas desativada."
                elif act == "toggle":
                    new_st = self._clap_detector.toggle()
                    from memory.config_manager import save_clap_detector_enabled
                    save_clap_detector_enabled(new_st)
                    self.ui.set_clap_status(new_st, self._clap_detector.is_healthy())
                    return f"Detecção de palmas {'ativada' if new_st else 'desativada'}."
                elif act == "configure":
                    cn = args.get("claps_needed")
                    vt = args.get("volume_threshold")
                    self._clap_detector.configure(claps_needed=cn, volume_threshold=vt)
                    from memory.config_manager import save_clap_config
                    save_clap_config({"claps_needed": self._clap_detector.config.claps_needed, "volume_threshold": self._clap_detector.config.volume_threshold})
                    return f"Configuração de palmas atualizada: {self._clap_detector.config.claps_needed} palmas necessárias."
                else:
                    st = "ativa" if self._clap_detector.enabled else "desativada"
                    healthy = "saudável" if self._clap_detector.is_healthy() else "em recuperação"
                    return f"Detecção de palmas está {st} ({healthy}), requer {self._clap_detector.config.claps_needed} palmas."

            elif name == "undo":
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    return ("Things I can undo, most recent first:\n"
                            + "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
                            ) if items else "I have not changed anything I can undo yet."
                else:
                    return await loop.run_in_executor(None, undo_stack.undo_last)

            elif name == "screen_process":
                import time as _t_mod
                _now = _t_mod.monotonic()
                _cooldown = 4.0  # seconds — covers echo window after speaking ends
                if self._vision_busy or (_now - self._vision_last_time) < _cooldown:
                    _wait = max(0, _cooldown - (_now - self._vision_last_time))
                    print(f"[Vision] ⏳ Cooldown active ({_wait:.1f}s remaining) — ignoring duplicate call")
                    return "Vision is still processing the previous request. I will not call this again."
                else:
                    self._vision_busy      = True
                    self._vision_last_time = _now
                    angle     = args.get("angle", "screen").lower()
                    user_text = args.get("text", "What do you see?")
                    if angle == "camera":
                        img_b, mime_t = await loop.run_in_executor(None, _capture_camera)
                        self.ui.start_camera_stream()
                        self._vision_cam_active = True
                        print(f"[Vision] 📷 Camera: {len(img_b):,} bytes")
                        _stall = "camera"
                    else:
                        img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                        print(f"[Vision] 🖥️  Screen: {len(img_b):,} bytes")
                        _stall = "screen"
                    self._pending_vision = (img_b, mime_t, user_text, angle)
                    return (
                        f"[VISION_ACTIVE] {_stall.capitalize()} captured and attached to this "
                        f"same exchange. Do not acknowledge and do not answer yet — the image "
                        f"is arriving with this result. Reply once, from what you actually see "
                        f"in it."
                    )

            elif name == "close_camera":
                self.ui.stop_camera_stream()
                return "Camera closed."

            elif name == "get_current_time":
                from core.time_utils import get_current_time_speech
                return get_current_time_speech()

            elif name == "system_status":
                r = await loop.run_in_executor(None, get_system_status)
                return str(r)

            elif name == "manage_monitor":
                action = args.get("action", "").lower().strip()
                topic  = args.get("topic", "").strip()
                if action == "add" and topic:
                    return await asyncio.to_thread(add_monitor, topic)
                elif action == "remove" and topic:
                    return await asyncio.to_thread(remove_monitor, topic)
                elif action == "list":
                    topics = await asyncio.to_thread(list_monitors)
                    return ("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored."
                else:
                    return "Specify action (add/remove/list) and a topic."

            elif name == "shutdown_jarvis":
                self.ui.write_log("SYS: Shutdown requested.")
                async def _do_shutdown():
                    await self._save_session_summary()
                    if self.session:
                        try:
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": "Say a brief natural goodbye to the user."}]},
                                turn_complete=True,
                            )
                        except Exception:
                            pass
                    await asyncio.sleep(1.5)
                    import os as _os
                    _os._exit(0)
                asyncio.create_task(_do_shutdown())
                return "Shutdown sequence initiated."

            elif self._action_registry.has(name):
                # file_processor: fall back to the currently-uploaded file when none is given
                if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                _ctx = {"player": self.ui, "speak": self.speak,
                        "response": None, "session_memory": None}
                r = await loop.run_in_executor(None, lambda: self._action_registry.run(name, args, _ctx))
                res = r or "Done."
                # web_search: mirror results to the on-screen content panel
                if (name == "web_search" and r
                        and not r.startswith("No results")
                        and not r.startswith("Search failed")):
                    _mode  = args.get("mode", "search")
                    _query = args.get("query") or ", ".join(args.get("items", []))
                    _label = f"{_mode.upper()} — {_query[:38]}" if _query else _mode.upper()
                    self.ui.show_content(_label, r)
                return res

            else:
                if self._plugin_registry.has(name):
                    r = await loop.run_in_executor(
                        None,
                        lambda: self._plugin_registry.run(name, args, player=self.ui, session_memory=None)
                    )
                    return r or "Done."
                else:
                    return f"Unknown tool: {name}"

        try:
            result = await asyncio.wait_for(_dispatch_tool(), timeout=timeout_s)
        except asyncio.TimeoutError:
            task.cancel(f"Timeout na espera ({timeout_s:.0f}s) — término em thread não confirmado")
            result = f"Tool '{name}' timed out after {timeout_s:.0f}s (execution thread not confirmed terminated)."
            logger.warning(
                f"[JARVIS] Tool '{name}' wait timed out after {timeout_s:.1f}s. "
                f"Task '{task.id}' state={task.state.value}. "
                f"Underlying thread termination is unconfirmed (running in background)."
            )
            try:
                self.ui.write_log(f"ERR: {name} — tempo esgotado ({timeout_s:.0f}s, execução não confirmada)")
            except Exception:
                pass
        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            logger.error(f"[JARVIS] Tool '{name}' failed: {e}", exc_info=True)
            traceback.print_exc()
            self.speak_error(name, e)

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        if task.is_cancelled() or (isinstance(result, str) and result.strip().lower() in ("browser action cancelled.", "action cancelled.", "typing cancelled.")):
            task.cancel(str(result)[:100])
        else:
            task.complete(str(result)[:100])
        task_manager.clear_active_task(task.id)

        tool_duration_ms = max(0.0, (time.monotonic() - t_tool_start) * 1000)
        logger.info(f"[TOOL_LATENCY] Tool execution completed: tool={name} | duration_ms={tool_duration_ms:.1f}ms")

        print(f"[JARVIS] 📤 {name} → {str(result)[:80]}")

        # A tool that declared itself NON_BLOCKING also says when its answer may
        # re-enter the conversation. Without this the model finishes whatever it
        # was saying and then reads the result out on top of it — which, for
        # something like a phone call already ringing, is exactly the noise the
        # non-blocking call was meant to avoid. Tools that declared nothing get
        # the API default and behave as they always have.
        _sched = (self._action_registry.scheduling(name)
                  or self._plugin_registry.scheduling(name))
        _extra = {"scheduling": _sched} if _sched else {}
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result},
            **_extra
        )

    def _push_out_audio_chunk(self, q: asyncio.Queue, chunk: dict) -> None:
        """Insert an audio chunk into out_queue with head-drop eviction.
        Runs strictly on the event loop thread."""
        if q is None or q is not self.out_queue or self.session is None:
            return
        if q.full():
            try:
                q.get_nowait()
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass
        try:
            q.put_nowait(chunk)
        except asyncio.QueueFull:
            pass

    def _push_offline_speech_segment(self, segment) -> None:
        """Enqueue an utterance segment into the bounded offline processing queue with head-drop eviction."""
        if getattr(self, "_offline_speech_queue", None) is None:
            self._offline_speech_queue = asyncio.Queue(maxsize=2)
        q = self._offline_speech_queue
        if q.full():
            try:
                q.get_nowait()
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass
        try:
            q.put_nowait(segment)
        except asyncio.QueueFull:
            pass

    async def _process_offline_speech_worker(self):
        """Background worker that transcribes and executes offline speech segments."""
        logger.info("[OfflineVoice] Offline speech worker started.")
        shutdown_ev = getattr(self, "_shutdown_event", None)

        while shutdown_ev is None or not shutdown_ev.is_set():
            if getattr(self, "_offline_speech_queue", None) is None:
                self._offline_speech_queue = asyncio.Queue(maxsize=2)
            q = self._offline_speech_queue

            try:
                segment = await asyncio.wait_for(q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            # If Gemini session returned while segment was queued, discard to avoid duplicate execution
            if self.session is not None and getattr(self, "_is_online", True):
                logger.info("[OfflineVoice] Discarding offline segment because online session is active.")
                continue

            # Transcribe audio segment off the event loop thread
            if not getattr(self, "_offline_stt", None):
                continue

            try:
                res = await asyncio.to_thread(
                    self._offline_stt.transcribe,
                    segment.audio_bytes,
                )
            except Exception as stt_err:
                logger.warning(f"[OfflineVoice] STT error: {stt_err}")
                continue

            if not res or not res.success or not res.text or not res.text.strip():
                continue

            text = res.text.strip()
            logger.info(f"[OfflineVoice] Transcribed: '{text}' (conf={res.confidence:.2f}, time={res.inference_time_ms:.1f}ms)")
            self.ui.write_log(f"VOZ (OFFLINE): \"{text}\"")

            # Route intent
            if not getattr(self, "_offline_intent_router", None):
                continue

            intent_res = self._offline_intent_router.route(res)
            logger.info(f"[OfflineVoice] Route result: intent={intent_res.intent}, status={intent_res.status.value}")

            from core.offline_intent_router import IntentStatus

            if intent_res.status == IntentStatus.AUTHORIZED_LOCAL:
                self.ui.set_state("THINKING")
                resp = await self._dispatch_offline_action(intent_res.action_name, intent_res.parameters)
                self.speak_offline(resp)
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")

            elif intent_res.status == IntentStatus.REQUIRES_CONFIRMATION:
                prompt = intent_res.confirmation_prompt or "Esta ação requer confirmação. Deseja continuar?"
                await self._dispatch_offline_action(intent_res.action_name, intent_res.parameters)
                self.speak_offline(prompt)

            elif intent_res.status == IntentStatus.BLOCKED_OFFLINE_POLICY:
                reason = intent_res.reason or "Esta ação requer conexão com a internet."
                self.ui.write_log(f"OFFLINE: {reason}")
                self.speak_offline(reason)

            elif intent_res.status == IntentStatus.REJECTED_SECURITY_RISK:
                reason = intent_res.reason or "Comando rejeitado por segurança."
                self.ui.write_log(f"SEGURANÇA: {reason}")
                self.speak_offline("Comando rejeitado por segurança.")

            elif intent_res.status == IntentStatus.UNKNOWN_INTENT:
                self.ui.write_log(f"OFFLINE: Comando \"{text}\" não reconhecido.")
                self.speak_offline("Desculpe, não reconheci esse comando offline.")

    async def _dispatch_offline_action(self, action_name: str | None, params: dict) -> str:
        """Execute a validated local action offline with double-layered policy check."""
        if not action_name:
            return "Nenhuma ação associada a este comando."

        from core.offline_policy import can_execute_offline, evaluate_step_offline
        allowed_offline = can_execute_offline(action_name)
        allowed, policy_reason = evaluate_step_offline(action_name, params=params, is_online=False)

        if not allowed or not allowed_offline:
            logger.warning(f"[OfflineVoice] Refused action '{action_name}' by offline policy: {policy_reason}")
            return policy_reason

        loop = asyncio.get_event_loop()

        # 1. Emergency stop / cancel
        if action_name in ("stop_all", "cancel"):
            sub_intent = params.get("sub_intent", "emergency_stop")
            if sub_intent == "speech_interrupt":
                self.interrupt()
                return "Fala interrompida."
            elif sub_intent == "task_cancel":
                task_manager.cancel_active_task(reason="Voz offline")
                self.interrupt()
                return "Tarefa cancelada."
            else:
                task_manager.stop_all(reason="Voz offline")
                self.interrupt()
                return "Operação interrompida."

        # 2. Local time
        if action_name == "get_current_time":
            from core.time_utils import get_current_time_speech
            return get_current_time_speech()

        # 3. System status
        if action_name == "system_status":
            from actions.system_monitor import get_system_status
            r = await loop.run_in_executor(None, get_system_status)
            return f"Status do sistema: {r}"

        # 4. Undo
        if action_name == "undo":
            from core import undo as undo_stack
            r = await loop.run_in_executor(None, undo_stack.undo_last)
            return r or "Ação desfeita com sucesso."

        # 5. Open app (with Portuguese feedback)
        if action_name == "open_app":
            app_name = params.get("app_name", "aplicativo")
            if hasattr(self, "_action_registry") and self._action_registry.has("open_app"):
                _ctx = {"player": self.ui, "speak": self.speak_offline, "response": None, "session_memory": None}
                res = await loop.run_in_executor(None, lambda: self._action_registry.run("open_app", params, _ctx))
                return f"Abrindo {app_name}." if ("Opened" in (res or "") or "ok" in (res or "").lower()) else (res or f"Abrindo {app_name}.")
            return f"Abrindo {app_name}."

        # 6. Window manager
        if action_name == "window_manager":
            if hasattr(self, "_action_registry") and self._action_registry.has("window_manager"):
                _ctx = {"player": self.ui, "speak": self.speak_offline, "response": None, "session_memory": None}
                res = await loop.run_in_executor(None, lambda: self._action_registry.run("window_manager", params, _ctx))
                return res or "Janelas organizadas."
            return "Comando de janelas concluído."

        # 7. Computer settings (shutdown, restart, etc. behind confirm gate)
        if action_name == "computer_settings":
            if hasattr(self, "_action_registry") and self._action_registry.has("computer_settings"):
                _ctx = {"player": self.ui, "speak": self.speak_offline, "response": None, "session_memory": None}
                res = await loop.run_in_executor(None, lambda: self._action_registry.run("computer_settings", params, _ctx))
                return res or "Configuração do computador solicitada."
            return "Configuração concluída."

        # 8. General verifiable local action fallback
        if hasattr(self, "_action_registry") and self._action_registry.has(action_name):
            _ctx = {"player": self.ui, "speak": self.speak_offline, "response": None, "session_memory": None}
            res = await loop.run_in_executor(None, lambda: self._action_registry.run(action_name, params, _ctx))
            return res or "Comando local executado com sucesso."

        return f"Ação '{action_name}' concluída."

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            # Gemini 3.x Live rejects the old realtime_input.media_chunks field
            # (what `media=...` maps to) and closes the socket with a 1007. Send
            # mic / phone PCM through the new `audio` field instead. Queue items
            # are {"data": <bytes>, "mime_type": <str>} from _listen_audio and
            # the phone relay.
            try:
                await asyncio.wait_for(
                    self.session.send_realtime_input(
                        audio=types.Blob(
                            data=msg["data"],
                            mime_type=msg.get("mime_type", "audio/pcm"),
                        )
                    ),
                    timeout=3.0,
                )
            except asyncio.TimeoutError:
                logger.warning("[JARVIS] send_realtime_input timeout (3.0s) — socket write stalled.")
                raise ConnectionResetError("Realtime audio send stalled: socket unacknowledged for >3.0s")
            except asyncio.CancelledError:
                raise

    async def _listen_audio(self):
        print("[JARVIS] 🎤 Mic started")
        loop = asyncio.get_event_loop()

        def callback(indata, frames, time_info, status):
            # Continuously feed frames to local stop detector (active even when speaking!)
            if hasattr(self, "_stop_detector") and self._stop_detector:
                self._stop_detector.feed(indata)

            # Feed frames to local clap detector
            if hasattr(self, "_clap_detector") and self._clap_detector:
                self._clap_detector.feed(indata)

            # ── Wake-word gate ───────────────────────────────────────────────
            # While asleep, the mic audio NEVER goes to Gemini (nothing is
            # streamed, so JARVIS can't respond to speech not addressed to it and
            # nothing leaves the machine). Frames are instead handed to the local
            # detector, which runs its model in ITS OWN thread — the cost here is
            # only a queue push, so the audio path is never slowed. When wake word
            # is off (default) or we're awake, this is a single boolean check.
            if self._wake_enabled and not self._awake:
                det = self._wake_detector
                if det is not None:
                    det.feed(indata)
                return
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking

            # ── Barge-in ─────────────────────────────────────────────────────
            # While JARVIS talks the mic is not streamed, but it is still worth
            # listening to locally: if the user starts speaking, cut the answer
            # short the way a person would stop when interrupted.
            #
            # The whole difficulty is echo — on speakers the mic hears JARVIS.
            # So the test is not "is the mic loud" but "is the mic louder than
            # the echo of what we are playing right now", sustained long enough
            # that a cough or a keystroke cannot trigger it.
            if jarvis_speaking:
                # Echo guard check: allow user voice barge-in / stop commands while JARVIS is speaking.
                # When LocalStopDetector is active, semantic analysis prevails over raw acoustic energy
                # to prevent false positives from conversational speech or natural room sounds.
                if hasattr(self, "_stop_detector") and self._stop_detector and getattr(self._stop_detector, "ready", False):
                    # Semantic detector is actively processing audio frames via feed() in real-time;
                    # semantic intent decision prevails without premature acoustic truncation.
                    # The frame already reached the stop detector above; it must NOT be
                    # streamed to Gemini while JARVIS talks, or the model hears its own voice.
                    return
                else:
                    try:
                        if not self._echo.is_user_speech(indata, SEND_SAMPLE_RATE, _pcm_level(indata)):
                            return
                        # Valid user speech detected over echo while speaking (fallback mode)
                        self.interrupt()
                    except Exception:
                        return

            # ── Echo tail ────────────────────────────────────────────────────
            # The speaking flag has dropped but the speakers have not finished.
            # Sending this to the model is how an assistant hears itself, decides
            # it was addressed, and answers its own last sentence. The microphone
            # stays OPEN — the guard only drops blocks that are our own voice, so
            # replying the instant it stops still works.
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(
                            indata, SEND_SAMPLE_RATE, _pcm_level(indata)):
                        return
                    self._tail_until = 0.0      # a real voice ends the tail early
                except Exception:
                    return
            elif self._echo._hist:
                self._echo.reset()

            # ── Push-to-talk ─────────────────────────────────────────────────
            # When it is on the microphone is closed by default and the chord
            # opens it, which is the whole point: nothing leaves the machine
            # unless you are holding the key.
            if self._ptt_enabled and not self._ptt_held:
                return
            
            if not self.ui.muted and not self._phone_active:
                lvl = _pcm_level(indata)
                now_m = time.monotonic()
                if lvl > 0.025:
                    self._user_speech_active = True
                    self._last_speech_time = now_m
                    if self._turn_t0_speech_end is not None:
                        self._turn_t0_speech_end = None
                elif self._user_speech_active and (now_m - self._last_speech_time > 0.20):
                    if self._turn_t0_speech_end is None:
                        self._turn_t0_speech_end = self._last_speech_time
                        self._turn_t1_transcription = None
                        self._turn_t2_ai_response = None
                        self._turn_t3_first_audio = None

                data = indata.tobytes()
                # Route audio to Gemini Live only while a live session is actively connected and online
                is_live = (
                    self.session is not None
                    and self.out_queue is not None
                    and getattr(self, "_is_online", True)
                )
                if is_live and not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(
                            self._push_out_audio_chunk,
                            self.out_queue,
                            {"data": data, "mime_type": "audio/pcm"}
                        )
                    except RuntimeError:
                        # Event loop was closed concurrently during shutdown
                        pass
                elif getattr(self, "_speech_accumulator", None) is not None and not loop.is_closed():
                    try:
                        seg = self._speech_accumulator.feed(indata)
                        if seg is not None:
                            loop.call_soon_threadsafe(self._push_offline_speech_segment, seg)
                    except Exception as acc_err:
                        logger.debug(f"[OfflineVoice] Accumulator feed error: {acc_err}")
                # Feed the live mic level to the HUD so the waveform reacts to
                # the user's actual voice while listening. Purely cosmetic — any
                # failure here must never disturb the mic.
                try:
                    self.ui.set_audio_level(lvl)
                except Exception:
                    pass

        def _open_mic(dev):
            return sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=dev,
                callback=callback,
            )

        shutdown_ev = getattr(self, "_shutdown_event", None)
        reload_ev   = getattr(self, "_mic_reload_event", None)

        while shutdown_ev is None or not shutdown_ev.is_set():
            try:
                # Which microphone. resolve() returns None for "system default" and
                # for a saved device that is no longer present — so a headset
                # unplugged since the last run falls back to the built-in mic
                # instead of raising on startup and taking the session with it.
                _mic_name = get_input_device()
                _mic_dev  = audio_devices.resolve(_mic_name, "input")
                if _mic_dev is not None:
                    print(f"[JARVIS] 🎤 Input device: {_mic_name}")
                try:
                    _mic_stream = _open_mic(_mic_dev)
                except Exception as _e:
                    # A device the picker listed but the driver will not open right
                    # now — exclusive mode, a webcam already in use, a virtual mic
                    # whose source went away. Chosen hardware failing must never
                    # mean the assistant cannot hear at all.
                    if _mic_dev is None:
                        raise
                    print(f"[JARVIS] ⚠️  Mic '{_mic_name}' failed: {_e} — using default")
                    try:
                        self.ui.write_log(
                            f"SYS: Microphone '{_mic_name}' unavailable — using system default."
                        )
                    except Exception:
                        pass
                    _mic_stream = _open_mic(None)

                self._mic_stream = _mic_stream
                with _mic_stream:
                    print("[JARVIS] 🎤 Mic stream open")
                    while shutdown_ev is None or not shutdown_ev.is_set():
                        if reload_ev is not None and reload_ev.is_set():
                            reload_ev.clear()
                            break
                        await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[JARVIS] ❌ Mic: {e}")
                self._mic_stream = None
                if shutdown_ev is not None and shutdown_ev.is_set():
                    break
                await asyncio.sleep(2.0)
            finally:
                self._mic_stream = None

    async def _flush_pending_vision(self) -> bool:
        """Send a captured frame immediately after its tool response.

        The frame is already in hand by the time `screen_process` returns — the
        capture happened inside the tool call. The old flow still made the model
        speak a turn first and only injected the image on that turn's
        turn_complete, which cost a whole extra round trip AND produced two
        spoken answers: one improvised without the picture, then the real one.
        Sending it here means the model has the tool result and the image before
        it generates anything, so the user gets one answer, sooner.
        """
        if not (self._pending_vision and self.session):
            return False

        import base64 as _b64
        img_b, mime_t, question, angle = self._pending_vision
        self._pending_vision = None
        b64 = _b64.b64encode(img_b).decode("ascii")
        print(f"[Vision] 📤 {len(img_b):,} bytes (angle={angle}) → main session")

        # Label the source. Without it the image arrives carrying nothing but
        # the user's own sentence, and a screenshot of this app — which has a
        # face in the middle of it — got read as a photo of the user. What the
        # label *means* is explained once, in the generated [SELF] block.
        src = ("[IMAGE SOURCE: WEBCAM]" if angle == "camera"
               else "[IMAGE SOURCE: SCREEN CAPTURE]")
        await self.session.send_client_content(
            turns={"role": "user", "parts": [
                {"inline_data": {"mime_type": mime_t, "data": b64}},
                {"text": f"{src}\n\n{question}"},
            ]},
            turn_complete=True,
        )

        if self._vision_cam_active:
            # Camera: stay busy until JARVIS has finished speaking the answer,
            # then close the preview.
            self._vision_cam_active    = False
            self._vision_close_pending = True
        else:
            self._vision_busy = False
        return True

    async def _receive_audio(self):
        print("[JARVIS] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    # ── Session resumption ───────────────────────────────────
                    # The server sends this periodically. `resumable` goes false
                    # while a turn is mid-flight — replaying a handle from that
                    # moment is what the flag exists to prevent — so only
                    # resumable handles are kept. This is three lines and it is
                    # the entire fix for "every reconnect forgets everything".
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            if self._resume_handle is None:
                                print("[JARVIS] 🔗 Session resumption armed")
                                logger.info("[JARVIS] Session resumption armed (resumable=True)")
                            self._resume_handle = _sru.new_handle

                    # ── GoAway handling ──────────────────────────────────────────────
                    _ga = getattr(response, "go_away", None)
                    if _ga is not None and not getattr(self, "_goaway_received", False):
                        self._goaway_received = True
                        tl_raw = getattr(_ga, "time_left", None)
                        tl_sec = _parse_time_left(tl_raw)
                        logger.info(f"[GOAWAY] time_left={tl_sec:.1f}s")
                        print(f"[JARVIS] ⚠️ [GOAWAY] time_left={tl_sec:.1f}s")

                        async def _graceful_goaway_reconnect(time_left_sec: float):
                            safe_margin = 2.0
                            max_wait = max(0.0, time_left_sec - safe_margin)
                            t_start = time.monotonic()
                            while (time.monotonic() - t_start) < max_wait:
                                is_busy = (
                                    getattr(self, "_speaking_active", False)
                                    or getattr(self, "_user_speech_active", False)
                                    or getattr(self, "_tool_in_flight", False)
                                )
                                if not is_busy:
                                    break
                                await asyncio.sleep(0.1)

                            print("[JARVIS] 🔄 GoAway: executando encerramento limpo antes do timeout do servidor.")
                            self.request_reconnect(keep_context=True, reason="server GoAway")

                        self._goaway_task = asyncio.create_task(_graceful_goaway_reconnect(tl_sec))

                    if response.data:
                        if self._interrupted:
                            pass  # discard: interrupted
                        else:
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            # Split into ~50 ms chunks so interrupt() stops audio within 50 ms
                            # (24000 Hz × 2 bytes/sample × 0.05 s = 2400 bytes per slice)
                            _audio_data = response.data
                            _SLICE = 2400
                            for _i in range(0, len(_audio_data), _SLICE):
                                self.audio_in_queue.put_nowait(_audio_data[_i : _i + _SLICE])

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            if self._interrupted:
                                # When interrupted, discard remaining transcript and visemes
                                pass
                            else:
                                txt = _clean_transcript(sc.output_transcription.text)
                                if self._turn_t2_ai_response is None:
                                    self._turn_t2_ai_response = time.monotonic()
                                # A turn that involves a tool call passes through
                                # several turn_completes, and the API re-sends the
                                # tail of the transcript across them. Comparing only
                                # against the previous chunk missed that — once
                                # out_buf had been flushed and emptied, the repeat
                                # sailed straight back in, which logged the answer
                                # twice AND made the avatar mouth it twice.
                                if txt and not _is_repeat_chunk(txt, out_buf):
                                    out_buf.append(txt)
                                    self._current_speaking_text = " ".join(out_buf)
                                    # Hand the words to the mouth as they arrive, so
                                    # the avatar can form the consonants the audio
                                    # alone cannot show. Pure string work — it adds
                                    # nothing measurable to the response path.
                                    self._visemes.feed_text(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                in_buf.append(txt)
                                self._last_user_speech = time.monotonic()
                                if self._turn_t0_speech_end is None:
                                    lst = getattr(self, "_last_speech_time", 0.0)
                                    if lst and (self._last_user_speech - lst) <= 3.0:
                                        self._turn_t0_speech_end = lst
                                    else:
                                        self._turn_t0_speech_end = max(0.0, self._last_user_speech - 0.4)
                                if self._turn_t1_transcription is None:
                                    self._turn_t1_transcription = time.monotonic()
                                combined_in = " ".join(in_buf).strip()
                                # Check if user commanded stop/cancellation
                                from core.semantic_intent import classify_voice_intent, VoiceIntentType
                                intent_res = classify_voice_intent(txt)
                                if not intent_res.is_cancellation and combined_in and combined_in != txt:
                                    intent_res = classify_voice_intent(combined_in)
                                is_cancel = intent_res.is_cancellation
                                is_echo = False
                                if is_cancel:
                                    clean_txt = re.sub(r"[^\w\s]", " ", txt.lower()).strip()
                                    unambiguous = bool(re.search(
                                        r"\b(pare|parar|espera|espere|cancela|cancelar|aborta|abortar|"
                                        r"interrompa|interromper|sil[eê]ncio|chega|basta|stop|halt|cala(\s+(a|essa))?\s+boca)\b",
                                        clean_txt
                                    ))
                                    if not unambiguous and getattr(self, "_is_speaking", False) and getattr(self, "_current_speaking_text", ""):
                                        clean_speaking = re.sub(r"[^\w\s]", " ", self._current_speaking_text.lower()).strip()
                                        tail_words = clean_speaking.split()[-3:] if clean_speaking else []
                                        if clean_txt in tail_words:
                                            is_echo = True
                                    if not is_echo:
                                        print(f"[JARVIS] 🛑 Voice cancel triggered ({intent_res.intent_type.value})")
                                        logger.info(f"[JARVIS] Voice cancel triggered: {intent_res.intent_type.value}")
                                        if intent_res.intent_type == VoiceIntentType.SPEECH_INTERRUPT:
                                            self.interrupt()
                                            log_text = "SYS: Fala interrompida por voz."
                                        elif intent_res.intent_type == VoiceIntentType.TASK_CANCEL:
                                            task_manager.cancel_active_task(reason="Voz (Gemini Live)")
                                            self.interrupt()
                                            log_text = "SYS: Tarefa cancelada por voz."
                                        else:
                                            task_manager.stop_all(reason="Voz (Gemini Live)")
                                            self.interrupt()
                                            log_text = "SYS: Parada de emergência por voz."
                                        try:
                                            self.ui.write_log(log_text)
                                        except Exception:
                                            pass

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            # If this turn_complete ends an interrupted response, clear the
                            # flag and skip all further processing for that turn.
                            if self._interrupted:
                                self._interrupted = False
                                in_buf  = []
                                out_buf = []
                                self._current_speaking_text = ""
                                self._visemes.reset()
                                if hasattr(self, "ui") and self.ui:
                                    try:
                                        if hasattr(self.ui, "clear_visemes"):
                                            self.ui.clear_visemes()
                                    except Exception:
                                        pass
                                self._play_cursor = 0.0
                                continue

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                from core.semantic_intent import classify_voice_intent, VoiceIntentType
                                intent_res = classify_voice_intent(full_in)
                                if intent_res.is_cancellation:
                                    print(f"[JARVIS] 🛑 Voice cancel triggered (turn complete: {intent_res.intent_type.value})")
                                    logger.info(f"[JARVIS] Voice cancel triggered (turn complete: {intent_res.intent_type.value})")
                                    if intent_res.intent_type == VoiceIntentType.SPEECH_INTERRUPT:
                                        self.interrupt()
                                    elif intent_res.intent_type == VoiceIntentType.TASK_CANCEL:
                                        task_manager.cancel_active_task(reason="Voz (turn complete)")
                                        self.interrupt()
                                    else:
                                        task_manager.stop_all(reason="Voz (turn complete)")
                                        self.interrupt()
                                else:
                                    # New user order: reset cancellation flag so new tasks run cleanly
                                    task_manager.reset_cancellation()
                                self._last_out_logged = ""   # new exchange
                                self.ui.write_log(f"You: {full_in}")
                                self._session_log.append(f"User: {full_in}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "user",
                                        "text": full_in,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            # Second line of defence: even if a repeat slips
                            # into a *fresh* buffer after a flush, never log the
                            # same answer (or a tail of it) twice in a row.
                            if full_out and len(full_out) >= _REPEAT_MIN and self._last_out_logged:
                                if full_out in self._last_out_logged:
                                    full_out = ""
                            if full_out:
                                self._last_out_logged = full_out
                                self.ui.write_log(f"{self._asst_name}: {full_out}")
                                self._session_log.append(f"{self._asst_name}: {full_out}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "jarvis",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            out_buf = []
                            self._current_speaking_text = ""
                            self._user_speech_active = False

                            # If a turn had user input or speech latch but produced no output audio batch, log silence/turn telemetry
                            if self._turn_t0_speech_end is not None and self._turn_t3_first_audio is None:
                                t0 = self._turn_t0_speech_end
                                t1 = self._turn_t1_transcription
                                t2 = self._turn_t2_ai_response
                                stt_ms = max(0.0, (t1 - t0) * 1000) if t1 is not None else -1.0
                                ai_ms = max(0.0, (t2 - (t1 or t0)) * 1000) if t2 is not None else -1.0
                                logger.info(
                                    f"[LATENCY_STAGE] Turn completed without audio output: "
                                    f"transcription_ms={stt_ms:.1f}ms, ai_response_ms={ai_ms:.1f}ms, first_audio_ms=none"
                                )

                            self._turn_t0_speech_end = None
                            self._turn_t1_transcription = None
                            self._turn_t2_ai_response = None
                            self._turn_t3_first_audio = None
                            self._last_speech_time = 0.0

                            if self._vision_close_pending:
                                # This turn_complete IS the vision answer — close camera + release busy flag
                                self._vision_close_pending = False
                                self._vision_busy = False
                                async def _cam_close():
                                    await asyncio.sleep(2.0)
                                    self.ui.stop_camera_stream()
                                asyncio.create_task(_cam_close())

                    if response.tool_call:
                        self._tool_in_flight = True
                        async def _run_tool_call(tc=response.tool_call):
                            try:
                                fn_responses = []
                                seen_ids = set()
                                for fc in tc.function_calls:
                                    if fc.id in seen_ids:
                                        logger.warning(f"[JARVIS] Duplicate tool_call id '{fc.id}' ignored.")
                                        continue
                                    seen_ids.add(fc.id)
                                    print(f"[JARVIS] 📞 {fc.name}")
                                    try:
                                        fr = await self._execute_tool(fc)
                                    except Exception as fc_err:
                                        logger.error(f"[JARVIS] Tool '{fc.name}' unhandled error: {fc_err}", exc_info=True)
                                        fr = types.FunctionResponse(
                                            id=fc.id,
                                            name=fc.name,
                                            response={"result": f"Tool execution failed: {fc_err}"}
                                        )
                                    fn_responses.append(fr)

                                if self.session and fn_responses:
                                    try:
                                        await self.session.send_tool_response(
                                            function_responses=fn_responses
                                        )
                                        await self._flush_pending_vision()
                                    except Exception as send_err:
                                        logger.warning(
                                            f"[JARVIS] Failed to send tool response to model: {send_err}"
                                        )
                            except Exception as e:
                                logger.error(f"[JARVIS] Tool execution error: {e}", exc_info=True)
                            finally:
                                self._tool_in_flight = False

                        asyncio.create_task(_run_tool_call())
        except Exception as e:
            print(f"[JARVIS] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    def _open_spk_stream(self, dev=None):
        _spk_name = get_output_device()
        _spk_dev  = audio_devices.resolve(_spk_name, "output") if dev is None else dev
        try:
            st = sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=_spk_dev,
            )
            st.start()
            return st
        except Exception as _e:
            if _spk_dev is None:
                raise
            print(f"[JARVIS] ⚠️  Output device '{_spk_name}' failed: {_e} — using default")
            try:
                self.ui.write_log(f"SYS: Speaker '{_spk_name}' unavailable — using system default.")
            except Exception:
                pass
            st = sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=None,
            )
            st.start()
            return st

    async def _play_audio(self):
        print("[JARVIS] 🔊 Play started")

        _spk_name = get_output_device()
        _spk_dev  = audio_devices.resolve(_spk_name, "output")
        if _spk_dev is not None:
            print(f"[JARVIS] 🔊 Output device: {_spk_name}")

        stream = self._open_spk_stream(_spk_dev)
        self._spk_stream = stream

        # Ask the device how far behind the speakers actually are, rather than
        # assuming. This is what the echo tail is sized from, so a machine with a
        # large audio buffer gets a correspondingly longer guard — and one with a
        # tiny buffer is not penalised with a delay it does not need.
        try:
            lat = float(getattr(stream, "latency", 0.0) or 0.0)
            if 0.0 < lat < 1.0:
                self._out_latency = lat
            print(f"[JARVIS] 🔊 Output latency {self._out_latency*1000:.0f} ms "
                  f"→ echo tail {(self._out_latency + _TAIL_MARGIN)*1000:.0f} ms")
        except Exception:
            pass

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.1
                    )
                except asyncio.TimeoutError:
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    continue

                if self._interrupted:
                    continue

                self.set_speaking(True)

                # Batch all immediately-available chunks into one write to reduce
                # thread-pool round-trips (was one asyncio.to_thread per 50ms slice).
                # Cap at ~200 ms so interrupt() still stops audio within ~200 ms.
                batch = bytearray(chunk)
                while len(batch) < 9600:   # 9600 bytes ≈ 200 ms at 24 kHz / 16-bit mono
                    try:
                        batch.extend(self.audio_in_queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break

                raw_bytes = bytes(batch)

                try:
                    # Reactivate stream if it was aborted or stopped
                    if stream is None or (hasattr(stream, "active") and not stream.active):
                        try:
                            if stream is not None:
                                stream.start()
                        except Exception:
                            try:
                                if stream is not None:
                                    stream.stop()
                                    stream.close()
                            except Exception:
                                pass
                            stream = self._open_spk_stream(_spk_dev)
                            self._spk_stream = stream

                    # Fire soundcard write task to threadpool immediately — zero wait for speakers!
                    write_task = asyncio.create_task(asyncio.to_thread(stream.write, raw_bytes))

                    # Measure latency upon first audio batch sent to speaker
                    if self._turn_t0_speech_end is not None and self._turn_t3_first_audio is None:
                        self._turn_t3_first_audio = time.monotonic()
                        t0 = self._turn_t0_speech_end
                        t1 = self._turn_t1_transcription or self._turn_t3_first_audio
                        t2 = self._turn_t2_ai_response or t1
                        t3 = self._turn_t3_first_audio

                        vad_stt_ms = max(0.0, (t1 - t0) * 1000)
                        ai_gen_ms = max(0.0, (t2 - t1) * 1000)
                        audio_ms = max(0.0, (t3 - t2) * 1000)
                        total_ms = max(0.0, (t3 - t0) * 1000)

                        logger.info(
                            f"[LATENCY_STAGE] Turn latency: total={total_ms:.1f}ms | "
                            f"transcription={vad_stt_ms:.1f}ms, ai_response={ai_gen_ms:.1f}ms, first_audio={audio_ms:.1f}ms"
                        )
                        print(
                            f"[JARVIS] ⚡ Resposta: total={total_ms:.0f}ms (STT: {vad_stt_ms:.0f}ms | IA: {ai_gen_ms:.0f}ms | Áudio: {audio_ms:.0f}ms)"
                        )

                    if "briefing_first_audio" not in _boot_timeline and "briefing_speech_start" in _boot_timeline:
                        _boot_timeline["briefing_first_audio"] = time.monotonic()
                        log_boot_timeline()

                    # Drive the HUD waveform and avatar visemes in parallel with hardware write
                    if not self._interrupted:
                        try:
                            pcm = np.frombuffer(raw_bytes, dtype=np.int16)
                            hop = _VIS_HOP / RECEIVE_SAMPLE_RATE
                            frames = _pcm_visemes(pcm, sr=RECEIVE_SAMPLE_RATE)
                            now = time.time()
                            # Physical floor: sound cannot exit faster than 1 callback block (_FIRST_SOUND).
                            # If _out_latency is available and larger, anchor to it so visual articulation
                            # matches the real acoustic onset at the speakers/DAC.
                            try:
                                eff_lat = float(self._out_latency or 0.0)
                            except (TypeError, ValueError):
                                eff_lat = 0.0
                            if eff_lat < _FIRST_SOUND:
                                eff_lat = _FIRST_SOUND

                            horizon = eff_lat + _CURSOR_SLACK
                            if not (now <= self._play_cursor <= now + horizon):
                                self._play_cursor = now + eff_lat
                            at = self._play_cursor
                            self._play_cursor += pcm.size / RECEIVE_SAMPLE_RATE
                            if frames:
                                frames = self._visemes.frames(frames, hop)
                                if not self._interrupted:
                                    self.ui.push_visemes(frames, hop, at)
                                self._out_level = max(f[0] for f in frames)
                                self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE,
                                                       self._out_level)
                            else:
                                lvl = _pcm_level(pcm)
                                if not self._interrupted:
                                    self.ui.set_audio_level(lvl)
                                self._out_level = lvl
                                self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, lvl)
                        except Exception:
                            pass

                    await write_task
                except asyncio.CancelledError:
                    raise
                except Exception as write_err:
                    if self._interrupted:
                        try:
                            if hasattr(stream, "stopped") and stream.stopped:
                                stream.start()
                        except Exception:
                            pass
                        continue

                    # Auto-recovery: audio output failure during playback
                    logger.warning(f"[JARVIS] Audio stream error: {write_err.__class__.__name__}. Auto-recovering...")
                    try:
                        self.ui.write_log("SYS: Audio output recovered.")
                    except Exception:
                        pass
                    try:
                        stream.stop()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass
                    try:
                        stream = self._open_spk_stream(_spk_dev)
                    except Exception as reopen_err:
                        logger.error(f"[JARVIS] Audio stream reopen failed: {reopen_err.__class__.__name__}")
                        await asyncio.sleep(0.2)
                        continue
                    self._spk_stream = stream
                    try:
                        await asyncio.to_thread(stream.write, bytes(batch))
                    except Exception:
                        pass
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[JARVIS] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            self._spk_stream = None
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

    # ── Morning briefing ────────────────────────────────────────────────────────

    async def _send_startup_briefing(self) -> None:
        """
        Direct morning briefing:
          Dispatches Spotify track launch and structured weather & news collection in parallel.
          Delivers direct spoken briefing as soon as data arrives (no waiting speech).
          Updates UI content drawer and speaks concise summary in pt-BR.
        """
        memory   = load_memory()
        identity = memory.get("identity", {})

        def _val(k: str) -> str:
            e = identity.get(k, {})
            return (e.get("value", "") if isinstance(e, dict) else str(e)).strip()

        from core.time_utils import get_current_time_str, get_local_now
        lang = _val("language")
        name = _val("name")
        time_str = get_current_time_str("%H:%M")
        safe_name = sanitize_text(name, max_chars=40)

        # Launch Spotify track and fetch briefing data concurrently
        spotify_task = asyncio.create_task(launch_spotify_track())
        briefing_task = asyncio.create_task(fetch_briefing_data())

        await asyncio.sleep(0.3)
        if not self.session:
            return

        # Inject last session context if available — pop removes it so it's never repeated
        last = await asyncio.to_thread(pop_last_session)
        session_clause = ""
        if last:
            try:
                _delta = (get_local_now().date() - datetime.strptime(last["date"], "%Y-%m-%d").date()).days
                _when  = "mais cedo hoje" if _delta == 0 else ("ontem" if _delta == 1 else f"há {_delta} dias")
            except Exception:
                _when = "na última sessão"
            safe_summary = wrap_untrusted(last.get("summary", ""), rotulo="resumo_sessao_anterior", max_chars=300)
            session_clause = (
                f"Mencione brevemente que {_when}, o usuário discutiu:\n{safe_summary}\n"
            )

        try:
            # 1. Check if cached briefing is available for instantaneous speech delivery
            cached_data = load_briefing_cache()
            if cached_data and (cached_data.weather or cached_data.news):
                _boot_timeline["briefing_data_ready"] = time.monotonic()
                briefing_data = cached_data
                # Refresh data in background without delaying speech
                asyncio.create_task(self._refresh_briefing_background())
            else:
                # First boot without cache: fast parallel fetch with short timeout (2.5s)
                try:
                    briefing_data = await asyncio.wait_for(fetch_briefing_data(overall_timeout=2.5), timeout=2.5)
                    _boot_timeline["briefing_data_ready"] = time.monotonic()
                    if briefing_data:
                        save_briefing_cache(briefing_data)
                except Exception as e:
                    self.ui.write_log(f"SYS: Briefing fetch timed out: {e!r}")
                    briefing_data = None
                    _boot_timeline["briefing_data_ready"] = time.monotonic()

            if not self.session:
                return

            # Non-blocking check for Spotify launch status to inform user if failed
            try:
                if spotify_task.done():
                    spotify_ok, spotify_err = spotify_task.result()
                else:
                    spotify_ok, spotify_err = await asyncio.wait_for(asyncio.shield(spotify_task), timeout=0.08)
                if not spotify_ok and spotify_err:
                    if briefing_data:
                        briefing_data.failed_services.append(spotify_err)
            except Exception:
                pass

            if briefing_data and (briefing_data.weather or briefing_data.news):
                # Show structured content on UI panel
                self.ui.show_content("BRIEFING — São Luís & Notícias", briefing_data.to_ui_display())

                # Direct prompt in pt-BR (concise, elegant, 4-6 sentences, no wait speech)
                p = briefing_data.to_prompt(
                    user_name=safe_name,
                    lang=lang or "pt-BR",
                    time_str=time_str,
                    session_context=session_clause,
                )
            else:
                err_msg = ""
                if briefing_data and briefing_data.failed_services:
                    err_msg = "; ".join(briefing_data.failed_services)
                    self.ui.show_content("BRIEFING — Serviços Indisponíveis", briefing_data.to_ui_display())
                self.ui.write_log(f"SYS: Briefing unavailable — {err_msg}")
                failed_clause = f" Falha nos serviços: {err_msg}." if err_msg else ""
                p = (
                    f"Abra diretamente com uma saudação calorosa (agora são {time_str}). "
                    "Informe brevemente com elegância que a previsão do tempo e as notícias não puderam ser obtidas no momento."
                    f"{failed_clause} "
                    "Convide o usuário para a próxima tarefa. "
                    f"Fale em português brasileiro ({lang or 'pt-BR'}) em no máximo 3 frases curtas. Não execute nenhuma ferramenta."
                )

            _boot_timeline["briefing_speech_start"] = time.monotonic()
            await self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": p}]},
                turn_complete=True,
            )
            print("[JARVIS] Startup briefing delivered directly.")
            log_boot_timeline()
        except Exception as e:
            print(f"[Briefing] Delivery error: {e}")
            self.ui.write_log("SYS: Could not deliver the morning briefing.")

    async def _refresh_briefing_background(self) -> None:
        """Fetch fresh weather & news in background and update cache + UI content drawer."""
        try:
            fresh_data = await fetch_briefing_data(overall_timeout=3.0)
            if fresh_data and (fresh_data.weather or fresh_data.news):
                save_briefing_cache(fresh_data)
                self.ui.show_content("BRIEFING — São Luís & Notícias", fresh_data.to_ui_display())
                print("[Briefing] 🔄 Cache e gaveta do briefing atualizados em segundo plano.")
        except Exception as e:
            print(f"[Briefing] Atualização em segundo plano: {e}")

    # ── Session memory ──────────────────────────────────────────────────────────

    async def _save_session_summary(self) -> None:
        """Summarise the current session in 1-2 sentences and save to long_term.json."""
        log = self._session_log
        if len(log) < 3:          # need at least one exchange to be worth saving
            return
        self._session_log = []    # reset immediately so the next session starts clean

        memory = load_memory()
        lang_entry = memory.get("identity", {}).get("language", {})
        lang = (lang_entry.get("value", "") if isinstance(lang_entry, dict) else str(lang_entry)).strip()
        lang = lang or "English"

        convo = "\n".join(log[-40:])   # cap at last 40 turns to stay within token budget
        prompt = (
            f"Summarize this conversation in 1-2 sentences in {lang}. "
            "Focus on what the user accomplished or discussed. "
            "Output ONLY the summary text, nothing else:\n\n" + convo
        )
        try:
            from core import gemini
            summary = await asyncio.to_thread(
                gemini.text, prompt, gemini.SMART, None, 30_000,
            )
            if summary:
                save_session_summary(summary, lang)
        except Exception as e:
            print(f"[Memory] ⚠️ Session summary failed: {e}")

    # ── System monitor ──────────────────────────────────────────────────────────

    async def _run_system_monitor(self) -> None:
        """Background task: voice alerts when metrics exceed thresholds."""
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session or not self._awake:
                continue
            # Don't interrupt an active conversation
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": alert}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[Monitor] ⚠️ Could not send alert: {e}")

    # ── Background monitor ──────────────────────────────────────────────────────

    async def _run_background_monitor(self) -> None:
        """Check user-configured topics once per day; speak alerts when new headlines appear."""
        await asyncio.sleep(300)          # wait 5 min after startup before first check
        while True:
            if self.session and self._awake:
                # Don't interrupt if user spoke recently or JARVIS is mid-sentence
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        memory = load_memory()
                        lang_e = memory.get("identity", {}).get("language", {})
                        lang   = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                f"Inform the user about this development naturally in {lang}. "
                                "One brief sentence only."
                            )
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            print("[JARVIS] Monitor alert sent.")
                            await asyncio.sleep(6)   # gap between consecutive alerts
                    except Exception as e:
                        print(f"[Monitor] ⚠️ Background check error: {e}")
            await asyncio.sleep(1800)     # check every 30 minutes

    # ── Proactive mode ──────────────────────────────────────────────────────────

    async def _run_proactive_mode(self) -> None:
        """
        Background task: periodically checks if the user has been silent long enough,
        then hands time + memory context to Gemini so it can decide what (if anything)
        to say proactively. No hardcoded rules — Gemini makes the call.
        """
        while True:
            await asyncio.sleep(60)   # evaluate once per minute

            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue

            if not self._proactive.should_trigger(self._last_user_speech):
                continue

            self._proactive.mark_triggered()

            try:
                memory       = await asyncio.to_thread(load_memory)
                monitors     = await asyncio.to_thread(list_monitors)
                recent_turns = self._session_log[-8:] if self._session_log else []
                prompt = self._proactive.build_prompt(
                    memory       = memory,
                    monitors     = monitors or None,
                    recent_turns = recent_turns or None,
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                print("[JARVIS] Proactive check-in.")
            except Exception as e:
                print(f"[Proactive] ⚠️ {e}")

    # ── Phone audio relay ────────────────────────────────────────────────────────

    async def _relay_phone_audio(self) -> None:
        """Forward phone mic PCM chunks from dashboard queue into the Gemini Live session."""
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                # No audio for 1 s → phone mic inactive, give PC mic back
                self._phone_active = False
                continue
            self._phone_active = True   # phone is streaming — silence PC mic
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                q_out = self.out_queue
                if q_out is not None:
                    self._push_out_audio_chunk(q_out, chunk)

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    # ── dashboard command relay ─────────────────────────────────────────────

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(
                    self._dashboard._command_queue.get(), timeout=0.5
                )
                if not text:
                    continue
                # Wait up to 8s for session to become ready after a wake
                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    # A remote command is deliberate control and the phone user
                    # has no desktop WAKE button — so it wakes JARVIS if asleep.
                    if self._wake_enabled and not self._awake:
                        self.wake(reason="remote command")
                    await self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": text}]},
                        turn_complete=True,
                    )
                    self.ui.write_log(f"[Web]: {text}")
                else:
                    print(f"[Dashboard] Dropped command (no session): {text}")
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[Dashboard] Command error: {e}")
                await asyncio.sleep(0.5)

    def _log_session_closed(
        self,
        live_model: str,
        api_version: str,
        resumed: bool,
        duration_sec: float,
        category: str,
        close_code: int | None,
        backoff: float | int,
        error_msg: str = "",
    ) -> None:
        with self._speaking_lock:
            speech_in_flight = bool(self._is_speaking)
        tool_in_flight = bool(self._tool_in_flight)
        resumed_str = "sim" if resumed else "não"
        sanitized_error = mask_sensitive(error_msg).replace("\r", " ").replace("\n", " ").strip() if error_msg else ""
        if len(sanitized_error) > 200:
            sanitized_error = sanitized_error[:197] + "..."

        logger.info(
            f"[JARVIS] Session closed: model={live_model} api_version={api_version} "
            f"enhanced={self._enhanced_live} tuned={self._tuned_live} resumed={resumed_str} "
            f"duration={duration_sec:.2f}s category={category} close_code={close_code} "
            f"backoff={backoff}s speech_in_progress={speech_in_flight} tool_in_progress={tool_in_flight}"
            + (f" error='{sanitized_error}'" if sanitized_error else "")
        )

    @staticmethod
    def _parse_time_left(val: object) -> float:
        return _parse_time_left(val)

    def _calculate_backoff(self, dur: float, category: str, max_ceiling: int | None = None) -> int:
        """Calculate connection backoff after a session closes.

        - voluntary_reconnect: always 0s (no backoff).
        - If the session was stable (>= 60s): resets to initial backoff (3s default, 2s if configured).
        - Rapid network failures (< 60s): progressive backoff doubling up to ceiling
          (default 60s, or instance _max_conn_backoff e.g. 16s).
        - Minimum backoff for any error drop is 1s.
        """
        if category == "voluntary_reconnect":
            return 0
        init_backoff = getattr(self, "_initial_conn_backoff", 3)
        if dur >= 60.0:
            return init_backoff
        ceiling = max_ceiling if max_ceiling is not None else getattr(self, "_max_conn_backoff", 60)
        if category in ("network", "other"):
            prev = getattr(self, "_conn_backoff", 0)
            if prev <= 0:
                return min(init_backoff, ceiling)
            return min(max(init_backoff, prev) * 2, ceiling)
        prev = getattr(self, "_conn_backoff", init_backoff)
        return max(1, prev if prev and prev > 0 else init_backoff)

    def _check_can_attempt_connect(self) -> bool:
        """Check if network connectivity permits attempting a remote live session connection.
        Returns True if connectivity is confirmed or unmonitored.
        Returns False only when confirmed offline by connectivity monitor or offline flag.
        """
        if hasattr(self, "_connectivity_monitor") and self._connectivity_monitor is not None:
            if not self._connectivity_monitor.is_online:
                return False
        if not getattr(self, "_is_online", True):
            return False
        return True

    async def _wait_for_network_restored(self, poll_interval: float = 2.0) -> None:
        """Wait until network connectivity is restored or shutdown is requested.
        Wakes immediately upon _network_restored_event.set() or _shutdown_event.set(), or checks periodically.
        Prevents blind reconnection loops and HUD flicker while offline.
        """
        shutdown_ev = getattr(self, "_shutdown_event", None)
        ev = getattr(self, "_network_restored_event", None)

        while not self._check_can_attempt_connect():
            if shutdown_ev is not None and shutdown_ev.is_set():
                return

            tasks = []
            if ev is not None:
                tasks.append(asyncio.create_task(ev.wait()))
            if shutdown_ev is not None:
                tasks.append(asyncio.create_task(shutdown_ev.wait()))

            if tasks:
                done, pending = await asyncio.wait(
                    tasks,
                    timeout=poll_interval,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                if shutdown_ev is not None and shutdown_ev.is_set():
                    return
                if ev is not None and ev.is_set():
                    ev.clear()
                    break
            else:
                await asyncio.sleep(poll_interval)

        self._conn_backoff = 1
        if ev is not None:
            ev.clear()
        logger.info("[JARVIS] Network restored — resuming remote connection loop.")

    async def _wait_reconnect_delay(self, delay: float) -> None:
        """Wait for the reconnect backoff delay, but wake up immediately if physical network connectivity is restored.
        Avoids race conditions where a restored network event might be cleared before being consumed.
        Differentiates physical network restoration (instant recovery) from remote API/session failures (which must
        respect progressive exponential backoff to prevent spin loops).
        """
        shutdown_ev = getattr(self, "_shutdown_event", None)
        if shutdown_ev is not None and shutdown_ev.is_set():
            return

        ev = getattr(self, "_network_restored_event", None)

        # 1. Physical network restoration event was already signaled
        if ev is not None and ev.is_set():
            logger.info("[JARVIS] Network restoration detected — reconnecting immediately.")
            ev.clear()
            self._conn_backoff = 1
            return

        # 2. Remote session failure or backoff interval: wait for delay,
        # but wake up early if physical network restores or shutdown occurs.
        tasks = []
        if ev is not None:
            tasks.append(asyncio.create_task(ev.wait()))
        if shutdown_ev is not None:
            tasks.append(asyncio.create_task(shutdown_ev.wait()))

        if tasks:
            done, pending = await asyncio.wait(
                tasks,
                timeout=delay,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()

            if shutdown_ev is not None and shutdown_ev.is_set():
                return

            if ev is not None and ev.is_set():
                logger.info("[JARVIS] Network restoration detected — waking reconnect loop immediately.")
                ev.clear()
                self._conn_backoff = 1
        else:
            await asyncio.sleep(delay)

    # ── main loop ───────────────────────────────────────────────────────────

    async def run(self):
        self._loop = asyncio.get_event_loop()
        self._reconnect_event = asyncio.Event()
        self._network_restored_event = asyncio.Event()

        # ── Wire the shared core services to the interface ───────────────────
        # The confirmation gate is useless without a way to ask, and a memory
        # trim is invisible without a way to say so. Both are bound once here
        # rather than passed down through every action signature.
        confirm_gate.bind(
            show = self.ui.show_confirm,
            hide = self.ui.hide_confirm,
            log  = self.ui.write_log,
        )
        set_trim_notifier(self.ui.write_log)

        # Wire task manager cancellation to interrupt audio
        task_manager.register_cancel_callback(self.interrupt)
        try:
            from core.hotkey import EmergencyStopHotkey
            if self._emergency_hotkey is None:
                self._emergency_hotkey = EmergencyStopHotkey(self._on_emergency_stop)
                self._emergency_hotkey.start()
        except Exception as e:
            print(f"[JARVIS] Emergency hotkey disabled: {e}")

        # Tell the device picker the exact rates the streams open at, from the
        # constants that actually open them — so it can never list a device that
        # cannot be opened at them.
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)

        # Enumerate audio devices off-thread. The settings drawer must never pay
        # for host-API enumeration on the Qt thread.
        audio_devices.prefetch()

        # Start dashboard (optional — needs: pip install fastapi "uvicorn[standard]" cryptography)
        try:
            from dashboard.server import DashboardServer
            self._dashboard = DashboardServer()
            self._dashboard.set_connect_callback(self._on_phone_connected)
            asyncio.create_task(self._dashboard.serve())
            # Runs for the whole lifetime, not just inside an active session
            asyncio.create_task(self._process_dashboard_commands())
        except Exception as e:
            print(f"[Dashboard] Disabled: {e}")
            self._dashboard = None

        # Start persistent microphone capture task (lives across reconnects and offline states)
        self._mic_reload_event = asyncio.Event()
        self._shutdown_event = asyncio.Event()
        self._mic_task = asyncio.create_task(self._listen_audio())

        # Start background offline voice worker
        if self._offline_speech_queue is None:
            self._offline_speech_queue = asyncio.Queue(maxsize=2)
        if self._offline_worker_task is None or self._offline_worker_task.done():
            self._offline_worker_task = asyncio.create_task(self._process_offline_speech_worker())

        self._routine_hook("start")
        session_start_time = None
        while True:
            shutdown_ev = getattr(self, "_shutdown_event", None)
            if shutdown_ev is not None and shutdown_ev.is_set():
                break

            # Prevent blind connection attempts while confirmed offline (Etapa 2D.5.5B - Achado 2)
            if not self._check_can_attempt_connect():
                logger.info("[JARVIS] Network offline — pausing remote connection until restored.")
                self.ui.set_state("SLEEPING")
                await self._wait_for_network_restored()
                if shutdown_ev is not None and shutdown_ev.is_set():
                    break

            _caught_rec_sig = None
            _caught_known_drop = None
            _caught_other_exc = None
            try:
                session_start_time = None
                print("[JARVIS] Connecting...")
                self.ui.set_state("THINKING")
                # Pick the rung to open the conversation on. A model resting
                # off a quota limit is skipped; the name is published back to
                # LIVE_MODEL so plugins follow whatever is actually in use.
                global LIVE_MODEL
                LIVE_MODEL = _gemini.live_model()
                live_model = LIVE_MODEL
                print(f"[JARVIS] Live model: {live_model}")

                _resumed_with = self._resume_handle is not None
                config = self._build_config()

                # Fresh client on every reconnect — avoids stale HTTP session state
                # v1alpha carries proactive audio; if it gets rejected we fall
                # back to v1beta.
                client = genai.Client(
                    api_key=_get_api_key(),
                    http_options={"api_version": "v1alpha" if self._enhanced_live else "v1beta"}
                )

                async with (
                    _connect_live_session(client, model=live_model, config=config, timeout=LIVE_CONNECT_TIMEOUT) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session          = session
                    self.audio_in_queue   = asyncio.Queue()
                    self.out_queue        = asyncio.Queue(maxsize=25)
                    self._turn_done_event = asyncio.Event()

                    # Reset offline accumulator and flush queue to prevent duplicate execution
                    if getattr(self, "_speech_accumulator", None) is not None:
                        self._speech_accumulator.reset()
                    if getattr(self, "_offline_speech_queue", None) is not None:
                        while not self._offline_speech_queue.empty():
                            try:
                                self._offline_speech_queue.get_nowait()
                            except (asyncio.QueueEmpty, Exception):
                                break

                    # Reset transient state that must not carry over from a previous session
                    self._pending_vision       = None
                    self._vision_cam_active    = False
                    self._vision_close_pending = False
                    self._vision_busy          = False
                    self._vision_last_time     = 0.0
                    self._interrupted          = False
                    self._goaway_received      = False

                    print("[JARVIS] Connected.")
                    self._routine_hook("notify_session_connected")
                    session_start_time = time.monotonic()
                    if "gemini_connected" not in _boot_timeline:
                        _boot_timeline["gemini_connected"] = session_start_time
                    if _resumed_with:
                        # Say it plainly: the difference between "it reconnected"
                        # and "it reconnected and still knows what we were doing"
                        # is the whole point, and it is invisible otherwise.
                        self.ui.write_log("SYS: Reconnected — conversation restored.")

                    # Wake word: if enabled, come up ASLEEP (mic gated, silent)
                    # until the user says "Hey Jarvis" or taps wake in the UI.
                    if self._wake_enabled:
                        self._ensure_wake_detector()
                        self._awake = False
                        self.ui.set_state("SLEEPING")
                        self.ui.write_log("SYS: JARVIS online — sleeping. Say 'Hey Jarvis' to wake me.")
                    else:
                        self._awake = True
                        self.ui.set_state("LISTENING")
                        self.ui.write_log("SYS: JARVIS online.")

                    if self._dashboard:
                        await self._dashboard.broadcast({"type": "status", "state": "active"})

                    self._reconnect_event.clear()  # ignore requests from before this session
                    tg.create_task(self._watch_reconnect())
                    tg.create_task(self._send_realtime())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(supervised("system_monitor", self._run_system_monitor, self.ui.write_log))
                    tg.create_task(supervised("background_monitor", self._run_background_monitor, self.ui.write_log))
                    tg.create_task(supervised("proactive_mode", self._run_proactive_mode, self.ui.write_log))
                    tg.create_task(supervised("sleep_watch", self._run_sleep_watch, self.ui.write_log))
                    if self._dashboard:
                        tg.create_task(supervised("phone_audio", self._relay_phone_audio, self.ui.write_log))

                    # Morning briefing — fires once per process launch (if enabled).
                    # Skipped in wake-word mode: it comes up asleep, and a briefing
                    # would mean talking while "asleep".
                    if not self._briefing_sent and get_brief_enabled() and self._awake:
                        self._briefing_sent = True
                        tg.create_task(self._send_startup_briefing())

            except* (KeyboardInterrupt, SystemExit):
                raise
            except* _ReconnectSignal as eg:
                _caught_rec_sig = eg.exceptions[0] if eg.exceptions else _ReconnectSignal()
            except* _KNOWN_LIVE_DROP_EXCEPTIONS as eg:
                _caught_known_drop = eg.exceptions[0] if eg.exceptions else eg
            except* Exception as eg:
                _caught_other_exc = eg.exceptions[0] if eg.exceptions else eg
            finally:
                self.session = None
                self.out_queue = None
                self._routine_hook("notify_session_lost")
                if len(self._session_log) >= 3:
                    asyncio.create_task(self._save_session_summary())

            dur = round(time.monotonic() - session_start_time, 2) if session_start_time is not None else 0.0
            api_ver = "v1alpha" if self._enhanced_live else "v1beta"

            if _caught_rec_sig is not None:
                print("[JARVIS] Voluntary reconnect requested.")
                if not getattr(_caught_rec_sig, "keep_context", True):
                    self._resume_handle = None
                self._conn_backoff = 0
                self._log_session_closed(
                    live_model=live_model,
                    api_version=api_ver,
                    resumed=_resumed_with,
                    duration_sec=dur,
                    category="voluntary_reconnect",
                    close_code=None,
                    backoff=0,
                    error_msg="",
                )
                self.set_speaking(False)
                self.ui.set_state("SLEEPING")
                if self._dashboard:
                    await self._dashboard.broadcast({"type": "status", "state": "sleeping"})
                continue

            if _caught_known_drop is not None or _caught_other_exc is not None:
                _primary_e = _caught_known_drop if _caught_known_drop is not None else _caught_other_exc
                err_str = str(_primary_e)
                sanitized_err = mask_sensitive(err_str)
                close_code = extract_close_code(_primary_e, err_str)
                category = classify_live_error(err_str, e=_primary_e, close_code=close_code)

                if _caught_known_drop is not None:
                    logger.info(f"[JARVIS] Live connection closed ({type(_primary_e).__name__}): {sanitized_err} | code={close_code}")
                else:
                    logger.error(f"[JARVIS] Error ({type(_primary_e).__name__}): {sanitized_err}", exc_info=_primary_e)

                # Invalid API key — evaluated first!
                if category == "bad_key":
                    self.ui.write_log("ERR: API key invalid — please re-enter your key.")
                    self.ui.set_state("SLEEPING")
                    self.ui.prompt_reconfig()
                    while not self.ui._win._ready:
                        await asyncio.sleep(1)
                    logger.info("[JARVIS] New API key saved — reconnecting...")
                    self._conn_backoff = 3
                    self._log_session_closed(
                        live_model=live_model,
                        api_version=api_ver,
                        resumed=_resumed_with,
                        duration_sec=dur,
                        category=category,
                        close_code=close_code,
                        backoff=self._conn_backoff,
                        error_msg=err_str,
                    )
                    continue

                # A resumption handle the server will not accept — expired, or
                # belonging to a session it has since dropped.
                if _resumed_with and (category == "resume_rejected" or "INVALID_ARGUMENT" in err_str):
                    logger.warning("[JARVIS] 🔗 Resumption handle rejected — starting a fresh session")
                    self.ui.write_log("SYS: Could not restore the conversation — starting fresh.")
                    self._resume_handle = None
                    self._conn_backoff = 1
                    self._log_session_closed(
                        live_model=live_model,
                        api_version=api_ver,
                        resumed=_resumed_with,
                        duration_sec=dur,
                        category=category,
                        close_code=close_code,
                        backoff=self._conn_backoff,
                        error_msg=err_str,
                    )
                    await asyncio.sleep(self._conn_backoff)
                    continue

                # Out of quota, or this model is not available to this key —
                # step down the ladder and reconnect straight away. This is the
                # difference between "JARVIS is quieter today" and "JARVIS does
                # not start today": one model means one daily limit, and the
                # limit always arrives mid-conversation.
                if _gemini.note_live_failure(live_model, err_str):
                    nxt = _gemini.live_model()
                    self.ui.write_log(
                        f"SYS: Switching to {nxt.split('/')[-1]} — the previous "
                        f"model is out of quota."
                        if nxt != live_model else
                        "SYS: Every live model is rate-limited — retrying.")
                    self._conn_backoff = 1 if nxt != live_model else 15
                    self._log_session_closed(
                        live_model=live_model,
                        api_version=api_ver,
                        resumed=_resumed_with,
                        duration_sec=dur,
                        category=category,
                        close_code=close_code,
                        backoff=self._conn_backoff,
                        error_msg=err_str,
                    )
                    await asyncio.sleep(self._conn_backoff)
                    continue

                # Turn-taking / media / thinking knobs rejected by the server
                # (preview API drift) — drop them first, because they are the
                # newest fields and the cheapest to lose. Proactive audio is
                # tried again on the next pass if the error persists.
                if self._tuned_live and category == "tuning_rejected":
                    self._tuned_live = False
                    logger.warning("[JARVIS] Live tuning rejected — reconnecting without it.")
                    self._conn_backoff = max(1, getattr(self, "_conn_backoff", 1))
                    self._log_session_closed(
                        live_model=live_model,
                        api_version=api_ver,
                        resumed=_resumed_with,
                        duration_sec=dur,
                        category=category,
                        close_code=close_code,
                        backoff=self._conn_backoff,
                        error_msg=err_str,
                    )
                    await asyncio.sleep(self._conn_backoff)
                    continue

                # Proactive audio rejected by the server (preview API drift) —
                # drop it and reconnect with the plain config.
                if self._enhanced_live and (
                    category == "proactive_rejected"
                    or (category == "tuning_rejected" and "proactiv" in err_str.lower())
                ):
                    self._enhanced_live = False
                    self.ui.write_log(
                        "SYS: Proactive audio unavailable — reconnecting without it."
                    )
                    self._conn_backoff = max(1, getattr(self, "_conn_backoff", 1))
                    self._log_session_closed(
                        live_model=live_model,
                        api_version=api_ver,
                        resumed=_resumed_with,
                        duration_sec=dur,
                        category=category,
                        close_code=close_code,
                        backoff=self._conn_backoff,
                        error_msg=err_str,
                    )
                    await asyncio.sleep(self._conn_backoff)
                    continue

                # Network / timeout errors — log clearly and back off
                self._conn_backoff = self._calculate_backoff(dur, category)
                if category == "network":
                    self.ui.write_log(
                        f"NET: Connection failed — retrying in {self._conn_backoff}s. "
                        "(a VPN may be required)"
                    )

                self._log_session_closed(
                    live_model=live_model,
                    api_version=api_ver,
                    resumed=_resumed_with,
                    duration_sec=dur,
                    category=category,
                    close_code=close_code,
                    backoff=self._conn_backoff,
                    error_msg=err_str,
                )

            self.set_speaking(False)
            self.ui.set_state("SLEEPING")

            if self._dashboard:
                await self._dashboard.broadcast({"type": "status", "state": "sleeping"})

            delay = getattr(self, "_conn_backoff", 2)
            logger.info(f"[JARVIS] Reconnecting in {delay}s...")
            await self._wait_reconnect_delay(delay)

        if getattr(self, "routine_host", None):
            try: await self.routine_host.shutdown(timeout=5.0)
            except Exception as e: logger.warning(f"Routine host shutdown error: {e}")

_app_instance_mutex = None


def ensure_single_instance(app_id: str = "JARVIS_MARK_LV_INSTANCE") -> bool:
    """
    Ensure single-instance execution on Windows via a named mutex.
    Returns True if this is the unique/first instance.
    If a duplicate is detected, brings the existing window to the front and returns False.
    """
    global _app_instance_mutex
    import os
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        mutex = kernel32.CreateMutexW(None, False, f"Global\\{app_id}")
        last_error = kernel32.GetLastError()
        ERROR_ALREADY_EXISTS = 183
        if last_error == ERROR_ALREADY_EXISTS:
            print("[JARVIS] ⚠️  Outra instância do JARVIS já está em execução. Encerrando duplicata.")
            try:
                user32 = ctypes.windll.user32
                hwnd = user32.FindWindowW(None, "JARVIS")
                if hwnd:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            return False
        _app_instance_mutex = mutex
        return True
    except Exception as e:
        logger.debug(f"[SingleInstance] Check error: {e}")
        return True


def main():
    _boot_timeline["start"] = time.monotonic()
    setup_logger()
    if not ensure_single_instance():
        return

    # Iniciar Spotify precocemente na primeira etapa do boot (reaproveita se aberto)
    def _spotify_early_worker():
        try:
            launch_spotify_early()
            _boot_timeline["spotify_launched"] = time.monotonic()
            for _ in range(40):
                if is_spotify_playing():
                    _boot_timeline["spotify_playing"] = time.monotonic()
                    break
                time.sleep(0.5)
        except Exception as e:
            logger.debug(f"[Spotify] Early boot launch error: {e}")

    threading.Thread(target=_spotify_early_worker, daemon=True).start()

    ui = JarvisUI("face.png")
    _boot_timeline["ui_ready"] = time.monotonic()

    def runner():
        ui.wait_for_api_key()
        jarvis = JarvisLive(ui)
        try:
            asyncio.run(jarvis.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True).start()
    ui.root.mainloop()


if __name__ == "__main__":
    main()