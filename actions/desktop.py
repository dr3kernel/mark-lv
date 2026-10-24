#desktop.py
import os
import sys
import json
import shutil
import subprocess
import tempfile
import platform
from pathlib import Path
import ast
import time
from datetime import datetime

pyautogui = None
_PYAUTOGUI: bool | None = None

def _ensure_pyautogui() -> bool:
    global pyautogui, _PYAUTOGUI
    if _PYAUTOGUI is not None:
        return _PYAUTOGUI
    try:
        import pyautogui as _pag
        pyautogui = _pag
        _PYAUTOGUI = True
    except ImportError:
        pyautogui = None
        _PYAUTOGUI = False
    return _PYAUTOGUI

def __getattr__(name: str):
    if name == "_PYAUTOGUI":
        return _ensure_pyautogui()
    if name == "pyautogui":
        _ensure_pyautogui()
        return globals()["pyautogui"]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"

from core import confirm

ENABLE_DESKTOP_EXEC: bool = False
MAX_CODE_LENGTH: int = 4096

_DISALLOWED_NAMES = {
    "getattr", "open", "ctypes", "eval", "exec", "compile",
    "__import__", "os", "sys", "subprocess", "socket",
}

_DISALLOWED_ATTRS = {
    "windll", "cdll", "system", "popen", "spawn",
}


def _validate_code_ast(code: str) -> tuple[bool, str]:
    """
    AST-level syntax and semantic check as a defense-in-depth measure.

    SECURITY NOTE:
    AST validation is NOT an operating system sandbox. It provides an extra layer of
    defense to reject dangerous identifiers, imports, and dunder traversals, but human
    review via the confirmation gate and keeping ENABLE_DESKTOP_EXEC=False are the primary
    safeguards.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return False, f"Syntax error in code: {e}"

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return False, "Import statements are disallowed."

        if isinstance(node, ast.Name):
            if node.id.startswith("__"):
                return False, f"Dunder identifier '{node.id}' is disallowed."
            if node.id.lower() in _DISALLOWED_NAMES:
                return False, f"Disallowed identifier: '{node.id}'."

        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return False, f"Dunder attribute access '{node.attr}' is disallowed."
            if node.attr.lower() in _DISALLOWED_ATTRS:
                return False, f"Disallowed attribute access: '{node.attr}'."

    return True, ""


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

def _get_api_key() -> str:
    path = _get_base_dir() / "config" / "api_keys.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]
    
def _get_desktop() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DESKTOP_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Desktop"

def _build_sandbox() -> dict:
    """
    Build a restricted dictionary environment for code execution.

    SECURITY NOTE:
    Restricting __builtins__ and globals does NOT create a true operating system sandbox
    in Python. Dunder traversing, memory exhaustion, and native interpreter quirks can
    theoretically bypass dictionary-level restrictions. Therefore, ENABLE_DESKTOP_EXEC
    is False by default, and human confirmation via confirm.request is the primary gate.
    """
    safe_builtins = {
        "print": print,
        "len": len, "str": str, "int": int, "float": float,
        "bool": bool, "list": list, "dict": dict, "tuple": tuple,
        "range": range, "enumerate": enumerate, "sorted": sorted,
        "isinstance": isinstance, "hasattr": hasattr,
        "max": max, "min": min, "sum": sum, "abs": abs,
        "zip": zip, "map": map, "filter": filter,
        "__import__": None,
    }

    sandbox = {
        "__builtins__": safe_builtins,
        "Path": Path,
        "time": time,
        "shutil": type("shutil", (), {
            "copy2":      shutil.copy2,
            "copytree":   shutil.copytree,
            "disk_usage": shutil.disk_usage,
        })(),
        "os_path": os.path,  
    }

    if _ensure_pyautogui():
        sandbox["pyautogui"] = pyautogui
    return sandbox


def _execute_generated_code(code: str, player=None, timeout: float = 5.0) -> str:
    """
    Execute Python code safely if ENABLE_DESKTOP_EXEC is explicitly True.

    Timeout implementation and limitations:
    Timeout is enforced via sys.settrace in the executing thread. On each Python bytecode
    instruction/line, the tracer compares elapsed time against the deadline and raises
    TimeoutError, which interrupts Python loops and statements cleanly without signals.
    CRITICAL LIMITATION: sys.settrace only fires during pure Python bytecode evaluation.
    It CANNOT interrupt blocking C extension or OS calls while they wait, such as
    time.sleep(), blocking network/file I/O, or blocking pyautogui calls.
    Because of this inherent limitation, timeout via settrace is only a secondary defense;
    keeping ENABLE_DESKTOP_EXEC=False by default and requiring human confirmation via
    confirm.request remain the essential and primary security boundaries.
    """
    if not ENABLE_DESKTOP_EXEC:
        return (
            "Desktop code execution (exec) is disabled by default for security. "
            "Use 'computer_control' for desktop actions."
        )

    if not code or code.strip() == "UNSAFE":
        return "This action cannot be performed safely."

    # Kod temizleme
    if code.startswith("```"):
        lines = code.split("\n")
        code  = "\n".join(lines[1:-1]).strip()

    if len(code) > MAX_CODE_LENGTH:
        return (
            f"Refused code: length ({len(code)}) exceeds maximum limit of "
            f"{MAX_CODE_LENGTH} bytes."
        )

    is_valid, err_msg = _validate_code_ast(code)
    if not is_valid:
        return f"Refused unsafe code: {err_msg}"

    if confirm.pending_title():
        return ("There is already a confirmation waiting on screen. "
                f"Please resolve '{confirm.pending_title()}' first.")

    def _do_exec() -> str:
        sandbox      = _build_sandbox()
        output_lines = []
        sandbox["__builtins__"]["print"] = lambda *a: output_lines.append(" ".join(str(x) for x in a))

        start_time = time.time()
        def _tracer(frame, event, arg):
            if time.time() - start_time > timeout:
                raise TimeoutError(f"Code execution timed out after {timeout} seconds.")
            return _tracer

        old_trace = sys.gettrace()
        sys.settrace(_tracer)
        try:
            compiled = compile(code, "<jarvis_desktop>", "exec")
            exec(compiled, sandbox)
            return "\n".join(output_lines) if output_lines else "Done."
        except TimeoutError as e:
            return f"Execution error: {e}"
        except Exception as e:
            print(f"[Desktop] Exec error: {e}\nCode:\n{code[:300]}")
            return f"Execution error: {e}"
        finally:
            sys.settrace(old_trace)

    return confirm.request(
        key="desktop_exec",
        title="EXECUTE DESKTOP CODE",
        detail=f"Target: actions/desktop.py (exec)\n\nCode to execute:\n{code}",
        run=_do_exec,
    )


def _ask_gemini_for_desktop_action(task: str) -> str:
    """
    Deprecated: Dynamic code generation for desktop automation is disabled for security.
    Mouse and keyboard actions are handled directly and safely by actions/computer_control.py.
    """
    return (
        "Refused: Dynamic desktop code generation is disabled for security. "
        "Use 'computer_control' for desktop automation."
    )

def set_wallpaper(image_path: str) -> str:
    path = Path(image_path).expanduser().resolve()
    if not path.exists():
        return f"Image not found: {image_path}"
    if path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
        return f"Unsupported format: {path.suffix}. Use jpg, png, bmp or webp."

    try:
        if _OS == "Windows":
            import ctypes
            if path.suffix.lower() in {".webp", ".png"}:
                try:
                    from PIL import Image
                    bmp_path = Path(tempfile.mktemp(suffix=".bmp"))
                    Image.open(path).convert("RGB").save(bmp_path, "BMP")
                    path = bmp_path
                except ImportError:
                    pass 
            ctypes.windll.user32.SystemParametersInfoW(20, 0, str(path), 3)
            return f"Wallpaper set: {path.name}"

        elif _OS == "Darwin":
            script = (
                f'tell application "System Events" to tell every desktop to '
                f'set picture to POSIX file "{path}"'
            )
            subprocess.run(["osascript", "-e", script], capture_output=True)
            return f"Wallpaper set: {path.name}"

        else:
            desktop_env = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
            uri = f"file://{path}"

            if "gnome" in desktop_env or "unity" in desktop_env:
                subprocess.run([
                    "gsettings", "set", "org.gnome.desktop.background",
                    "picture-uri", uri
                ], capture_output=True)
                subprocess.run([
                    "gsettings", "set", "org.gnome.desktop.background",
                    "picture-uri-dark", uri
                ], capture_output=True)

            elif "kde" in desktop_env:
                # KDE Plasma
                script = f"""
var allDesktops = desktops();
for (var i = 0; i < allDesktops.length; i++) {{
    d = allDesktops[i];
    d.wallpaperPlugin = "org.kde.image";
    d.currentConfigGroup = ["Wallpaper", "org.kde.image", "General"];
    d.writeConfig("Image", "file://{path}");
}}
"""
                subprocess.run(
                    ["qdbus", "org.kde.plasmashell", "/PlasmaShell",
                     "org.kde.PlasmaShell.evaluateScript", script],
                    capture_output=True
                )

            elif "xfce" in desktop_env:
                subprocess.run([
                    "xfconf-query", "-c", "xfce4-desktop",
                    "-p", "/backdrop/screen0/monitor0/workspace0/last-image",
                    "-s", str(path)
                ], capture_output=True)

            else:
                result = subprocess.run(
                    ["feh", "--bg-scale", str(path)],
                    capture_output=True
                )
                if result.returncode != 0:
                    return (
                        f"Could not set wallpaper automatically on {desktop_env}. "
                        f"Try manually or install 'feh'."
                    )

            return f"Wallpaper set: {path.name}"

    except Exception as e:
        return f"Could not set wallpaper: {e}"


def set_wallpaper_from_url(url: str) -> str:
    try:
        import urllib.request
        suffix = Path(url.split("?")[0]).suffix or ".jpg"
        tmp    = Path(tempfile.mktemp(suffix=suffix))
        urllib.request.urlretrieve(url, str(tmp))
        result = set_wallpaper(str(tmp))
        try:
            tmp.unlink()
        except Exception:
            pass
        return result
    except Exception as e:
        return f"Could not download wallpaper: {e}"


def get_current_wallpaper() -> str:
    try:
        if _OS == "Windows":
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop"
            )
            val, _ = winreg.QueryValueEx(key, "Wallpaper")
            winreg.CloseKey(key)
            return f"Current wallpaper: {val}"

        elif _OS == "Darwin":
            script = (
                'tell application "System Events" to get picture of desktop 1'
            )
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True
            )
            return f"Current wallpaper: {result.stdout.strip()}"

        else:
            desktop_env = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
            if "gnome" in desktop_env or "unity" in desktop_env:
                result = subprocess.run(
                    ["gsettings", "get", "org.gnome.desktop.background", "picture-uri"],
                    capture_output=True, text=True
                )
                return f"Current wallpaper: {result.stdout.strip()}"
            return "Wallpaper path retrieval not supported for this desktop environment."

    except Exception as e:
        return f"Could not get wallpaper: {e}"

FILE_TYPE_MAP = {
    "Images":      {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".ico", ".heic"},
    "Documents":   {".pdf", ".doc", ".docx", ".txt", ".xls", ".xlsx",
                    ".ppt", ".pptx", ".csv", ".odt", ".ods", ".odp"},
    "Videos":      {".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".m4v"},
    "Music":       {".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a"},
    "Archives":    {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
    "Code":        {".py", ".js", ".ts", ".html", ".css", ".json", ".xml",
                    ".cpp", ".java", ".cs", ".go", ".rs", ".sh", ".php"},
    "Executables": {".exe", ".msi", ".bat", ".cmd", ".sh", ".appimage", ".deb", ".rpm"},
}

_SKIP_EXTENSIONS = {
    "Windows": {".lnk", ".url"},
    "Darwin":  {".webloc"},
    "Linux":   {".desktop"},
}


def organize_desktop(mode: str = "by_type") -> str:
    desktop       = _get_desktop()
    skip_exts     = _SKIP_EXTENSIONS.get(_OS, set())
    moved, skipped = [], []

    for item in desktop.iterdir():
        if item.is_dir() or item.name.startswith("."):
            continue
        if item.suffix.lower() in skip_exts:
            continue

        if mode == "by_date":
            mtime       = datetime.fromtimestamp(item.stat().st_mtime)
            folder_name = mtime.strftime("%Y-%m")
        else:
            ext         = item.suffix.lower()
            folder_name = "Others"
            for folder, exts in FILE_TYPE_MAP.items():
                if ext in exts:
                    folder_name = folder
                    break

        target_dir = desktop / folder_name
        target_dir.mkdir(exist_ok=True)
        new_path = target_dir / item.name

        if new_path.exists():
            skipped.append(item.name)
            continue

        shutil.move(str(item), str(new_path))
        moved.append(f"{item.name} → {folder_name}/")

    result = f"Desktop organized ({mode}): {len(moved)} files moved."
    if moved:
        result += "\n" + "\n".join(moved[:8])
        if len(moved) > 8:
            result += f"\n... and {len(moved) - 8} more."
    if skipped:
        result += f"\n{len(skipped)} file(s) skipped (name conflict)."
    return result


def list_desktop() -> str:
    desktop = _get_desktop()
    items   = []
    for item in sorted(desktop.iterdir()):
        if item.name.startswith("."):
            continue
        if item.is_dir():
            try:
                count = len(list(item.iterdir()))
            except PermissionError:
                count = "?"
            items.append(f"📁 {item.name}/ ({count} items)")
        else:
            size     = item.stat().st_size
            size_str = (
                f"{size / 1024:.1f} KB" if size < 1024 * 1024
                else f"{size / 1024 / 1024:.1f} MB"
            )
            items.append(f"📄 {item.name} ({size_str})")

    if not items:
        return "Desktop is empty."
    return f"Desktop ({len(items)} items):\n" + "\n".join(items)


def clean_desktop() -> str:
    desktop     = _get_desktop()
    skip_exts   = _SKIP_EXTENSIONS.get(_OS, set())
    today       = datetime.now().strftime("%Y-%m-%d")
    archive_dir = desktop / f"Desktop Archive {today}"
    archive_dir.mkdir(exist_ok=True)

    moved = 0
    for item in desktop.iterdir():
        if item.is_dir() or item.name.startswith("."):
            continue
        if item.suffix.lower() in skip_exts:
            continue
        new_path = archive_dir / item.name
        if not new_path.exists():
            shutil.move(str(item), str(new_path))
            moved += 1

    return f"Desktop cleaned: {moved} files archived to '{archive_dir.name}'."


def get_desktop_stats() -> str:
    desktop    = _get_desktop()
    files      = [i for i in desktop.iterdir() if i.is_file()]
    folders    = [i for i in desktop.iterdir() if i.is_dir()]
    total_size = sum(f.stat().st_size for f in files if f.exists())
    size_str   = (
        f"{total_size / 1024:.1f} KB" if total_size < 1024 * 1024
        else f"{total_size / 1024 / 1024:.1f} MB"
    )
    return (
        f"Desktop stats ({_OS}):\n"
        f"  Files   : {len(files)}\n"
        f"  Folders : {len(folders)}\n"
        f"  Size    : {size_str}\n"
        f"  Path    : {desktop}"
    )

def desktop_control(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    parameters:
        action : wallpaper | wallpaper_url | current_wallpaper |
                 organize  | clean | list | stats |
                 task (AI-powered)
        path   : image path for 'wallpaper'
        url    : image URL for 'wallpaper_url'
        mode   : 'by_type' or 'by_date' for 'organize'
        task   : natural language description for AI-powered actions
    """
    if _OS not in ("Windows", "Darwin", "Linux") or not _get_desktop().exists():
        return "Controle de área de trabalho indisponível no celular."
    params = parameters or {}
    action = params.get("action", "").lower().strip()
    task   = params.get("task", "").strip()

    if player:
        player.write_log(f"[desktop] {action or task[:40]}")

    try:
        if action == "wallpaper":
            path = params.get("path", "")
            return set_wallpaper(path) if path else "No image path provided."

        elif action == "wallpaper_url":
            url = params.get("url", "")
            return set_wallpaper_from_url(url) if url else "No URL provided."

        elif action == "current_wallpaper":
            return get_current_wallpaper()

        elif action == "organize":
            return organize_desktop(params.get("mode", "by_type"))

        elif action == "clean":
            return clean_desktop()

        elif action == "list":
            return list_desktop()

        elif action == "stats":
            return get_desktop_stats()

        elif action == "task" or task:
            return (
                "Arbitrary desktop automation tasks and mouse/keyboard actions are "
                "handled by 'computer_control'. Please use 'computer_control' for "
                "clicks, typing, hotkeys, scrolling, or screenshots."
            )

        else:
            if action:
                return (
                    f"Unknown desktop action '{action}'. Note: Arbitrary desktop automation "
                    "tasks and mouse/keyboard actions are handled by 'computer_control'."
                )
            return "No action or task specified."

    except Exception as e:
        print(f"[Desktop] Error: {e}")
        return f"Desktop control error: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "desktop_control",
    "description": "Controls the desktop: wallpaper, organize, clean, list, stats.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "wallpaper | wallpaper_url | current_wallpaper | organize | clean | list | stats"
            },
            "path": {
                "type": "STRING",
                "description": "Image path for wallpaper"
            },
            "url": {
                "type": "STRING",
                "description": "Image URL for wallpaper_url"
            },
            "mode": {
                "type": "STRING",
                "description": "by_type or by_date for organize"
            },
            "task": {
                "type": "STRING",
                "description": "Natural language desktop task (deprecated: use computer_control instead)"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": desktop_control,
}
