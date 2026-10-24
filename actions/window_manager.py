"""
actions/window_manager.py — Native Windows window manager for JARVIS.

Features:
- Dynamic window layouts for 2, 3, and 4 windows (split, columns, grid).
- Multi-monitor detection, mouse-target monitor work area, and per-monitor calculation (excludes taskbar).
- Non-fixed coordinates: calculated dynamically as fractions of available work area.
- Process-name and title matching with high tolerance (e.g. Chrome tabs, Dashboard).
- Automatic application launching with 5s timeout if requested target is not open.
- Window state restoration (un-minimize and un-maximize via SW_RESTORE) before SetWindowPos.
- Post-positioning verification with exact native failure diagnostics (e.g. UAC admin elevation).
- Restoration of previous window layouts with full integration into core.undo.
- Safe off-screen window recovery (repositions windows lost outside virtual display bounds).
- TaskManager cancellation compliance at every step.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from core import task_manager
from core.undo import push_undo

logger = logging.getLogger("jarvis")

# Win32 Constants
SW_RESTORE = 9
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
DWMWA_CLOAKED = 14

# History of window layouts for undo/restore: list of lists of (hwnd, x, y, w, h)
_layout_history: List[List[Tuple[int, int, int, int, int]]] = []


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _ensure_input_desktop() -> None:
    """Ensure the calling thread is attached to the interactive input desktop."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            user32.SetThreadDesktop(hdesk)
    except Exception:
        pass


def get_window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """Get window coordinates (left, top, right, bottom)."""
    if sys.platform != "win32":
        return (0, 0, 800, 600)
    _ensure_input_desktop()
    user32 = ctypes.windll.user32
    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return (rect.left, rect.top, rect.right, rect.bottom)


def get_window_process_name(hwnd: int) -> str:
    """Get executable filename (e.g. 'chrome.exe') that owns hwnd."""
    if sys.platform != "win32":
        return ""
    try:
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        kernel32 = ctypes.windll.kernel32
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                full_path = buf.value
                return full_path.split("\\")[-1].lower()
            return ""
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        return ""


def get_monitors() -> List[Dict[str, Any]]:
    """Enumerate all connected monitors and their usable work areas (excluding taskbar)."""
    if sys.platform != "win32":
        return [{"index": 1, "work": (0, 0, 1920, 1080), "is_primary": True}]

    _ensure_input_desktop()
    user32 = ctypes.windll.user32
    monitors: List[Dict[str, Any]] = []

    def _mon_enum(hMon, hdc, lprc, lparam):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hMon, ctypes.byref(mi))
        monitors.append({
            "hmon": hMon,
            "monitor": (mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom),
            "work": (mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom),
            "is_primary": bool(mi.dwFlags & 1),
        })
        return True

    MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)
    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_mon_enum), 0)

    # Sort so primary is index 1
    monitors.sort(key=lambda m: not m["is_primary"])
    for idx, m in enumerate(monitors, 1):
        m["index"] = idx
    return monitors


def get_target_monitor_work_area(monitor_idx: int = 1) -> Tuple[int, int, int, int]:
    """Get work area (left, top, right, bottom) for specified monitor index (1-based)."""
    monitors = get_monitors()
    if not monitors:
        return (0, 0, 1536, 816)
    target = next((m for m in monitors if m["index"] == monitor_idx), monitors[0])
    return target["work"]


def get_mouse_monitor_work_area() -> Tuple[int, int, int, int]:
    """Get usable work area of the monitor where the user's mouse pointer is currently located."""
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    _ensure_input_desktop()
    user32 = ctypes.windll.user32
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    # MONITOR_DEFAULTTONEAREST = 2
    hmon = user32.MonitorFromPoint(pt, 2)
    if hmon:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return (mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom)
    return get_target_monitor_work_area(1)


def get_visible_windows() -> List[Dict[str, Any]]:
    """Return top-level application windows that are visible to the user."""
    if sys.platform != "win32":
        return []

    _ensure_input_desktop()
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    windows: List[Dict[str, Any]] = []
    fg_hwnd = user32.GetForegroundWindow()

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def _enum_cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True

        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True

        # Filter out system artifacts, taskbars, and cloaked background windows
        if title in (
            "Program Manager", "Settings", "Microsoft Text Input Application",
            "Windows Shell Experience Host", "Shell Handwriting Canvas",
            "GDI+ Window (TabTip.exe)", "GDI+ Window (AMDRSServ.exe)",
            "Alternância de Tarefas", "Medidor de Bateria",
            "Janela de estouro da bandeja do sistema."
        ):
            return True

        cloaked = ctypes.c_int(0)
        try:
            dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if cloaked.value != 0:
                return True
        except Exception:
            pass

        rect = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top

        # Ignore zero-size or tiny hidden windows
        if w < 100 or h < 80:
            return True

        proc_name = get_window_process_name(hwnd)
        windows.append({
            "hwnd": hwnd,
            "title": title,
            "process_name": proc_name,
            "rect": (rect.left, rect.top, rect.right, rect.bottom),
            "width": w,
            "height": h,
            "is_minimized": bool(user32.IsIconic(hwnd)),
            "is_maximized": bool(user32.IsZoomed(hwnd)),
            "is_foreground": (hwnd == fg_hwnd),
            "z_order": len(windows),
        })
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
    return windows


ALIASES: Dict[str, Dict[str, List[str]]] = {
    "navegador": {
        "proc": ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"],
        "title": ["chrome", "edge", "firefox", "brave", "opera", "navegador", "browser"],
    },
    "browser": {
        "proc": ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"],
        "title": ["chrome", "edge", "firefox", "brave", "opera", "navegador", "browser"],
    },
    "chrome": {
        "proc": ["chrome.exe"],
        "title": ["chrome", "google chrome"],
    },
    "google chrome": {
        "proc": ["chrome.exe"],
        "title": ["chrome", "google chrome"],
    },
    "edge": {
        "proc": ["msedge.exe"],
        "title": ["edge", "microsoft edge"],
    },
    "dashboard": {
        "proc": ["python.exe", "pythonw.exe", "jarvis.exe"],
        "title": ["dashboard", "jarvis", "mark lv", "painel"],
    },
    "jarvis": {
        "proc": ["python.exe", "pythonw.exe", "jarvis.exe"],
        "title": ["dashboard", "jarvis", "mark lv", "painel"],
    },
    "código": {
        "proc": ["code.exe", "pycharm64.exe", "pycharm.exe", "sublime_text.exe", "notepad++.exe"],
        "title": ["code", "visual studio", "vscode", "pycharm", "sublime", "editor"],
    },
    "codigo": {
        "proc": ["code.exe", "pycharm64.exe", "pycharm.exe", "sublime_text.exe", "notepad++.exe"],
        "title": ["code", "visual studio", "vscode", "pycharm", "sublime", "editor"],
    },
    "editor": {
        "proc": ["code.exe", "pycharm64.exe", "pycharm.exe", "sublime_text.exe", "notepad++.exe"],
        "title": ["code", "visual studio", "vscode", "pycharm", "sublime", "editor"],
    },
    "vscode": {
        "proc": ["code.exe"],
        "title": ["visual studio code", "code", "vscode"],
    },
    "terminal": {
        "proc": ["windowsterminal.exe", "powershell.exe", "cmd.exe"],
        "title": ["cmd", "powershell", "terminal", "prompt"],
    },
    "spotify": {
        "proc": ["spotify.exe"],
        "title": ["spotify"],
    },
    "música": {
        "proc": ["spotify.exe"],
        "title": ["spotify", "music", "música"],
    },
    "notepad": {
        "proc": ["notepad.exe"],
        "title": ["notepad", "bloco de notas"],
    },
    "bloco de notas": {
        "proc": ["notepad.exe"],
        "title": ["notepad", "bloco de notas"],
    },
}


def launch_application_and_wait(app_name: str, timeout_s: float = 5.0) -> Optional[Dict[str, Any]]:
    """
    Launch application if not open, and wait up to timeout_s for its window to appear.
    """
    try:
        from actions.open_app import open_app
        open_app(parameters={"app_name": app_name})
    except Exception as e:
        logger.warning(f"launch_application_and_wait: open_app failed: {e}")
        try:
            import os
            os.startfile(app_name)
        except Exception:
            pass

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(0.3)
        wins = match_windows_by_keywords([app_name], max_count=1, auto_launch=False)
        if wins:
            return wins[0]
    return None


def match_windows_by_keywords(
    keywords: List[str],
    max_count: int,
    auto_launch: bool = False
) -> List[Dict[str, Any]]:
    """
    Match visible windows against natural voice keywords like 'navegador', 'dashboard', 'chrome'.
    Uses process name and window title tolerance.
    When Chrome or other app has multiple windows, orders them by recency/Z-order.
    If auto_launch is True and a requested application window is missing, launches and waits up to 5s.
    """
    all_windows = get_visible_windows()
    selected: List[Dict[str, Any]] = []
    used_hwnds = set()

    for kw in keywords:
        clean_kw = kw.strip().lower()
        alias_data = ALIASES.get(clean_kw, {
            "proc": [f"{clean_kw}.exe"],
            "title": [clean_kw],
        })
        target_procs = alias_data.get("proc", [])
        target_titles = alias_data.get("title", [clean_kw])

        # Find candidate windows
        candidates = []
        for w in all_windows:
            if w["hwnd"] in used_hwnds:
                continue
            proc_match = any(p in w.get("process_name", "").lower() for p in target_procs)
            title_match = any(t in w["title"].lower() for t in target_titles)
            if proc_match or title_match:
                # Priority: foreground window first, then by EnumWindows Z-order
                score = (2 if w.get("is_foreground") else 0) + (1 if not w.get("is_minimized") else 0)
                candidates.append((score, -w.get("z_order", 0), w))

        if candidates:
            candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
            chosen = candidates[0][2]
            selected.append(chosen)
            used_hwnds.add(chosen["hwnd"])
        elif auto_launch and clean_kw not in ("dashboard", "jarvis"):
            # App not found, attempt auto-launch with 5s timeout
            logger.info(f"match_windows_by_keywords: '{clean_kw}' not open. Auto-launching and waiting 5s...")
            launched_win = launch_application_and_wait(clean_kw, timeout_s=5.0)
            if launched_win and launched_win["hwnd"] not in used_hwnds:
                selected.append(launched_win)
                used_hwnds.add(launched_win["hwnd"])

        if len(selected) >= max_count:
            break

    # If we still need more windows to satisfy the layout count, fill with remaining visible windows
    if len(selected) < max_count:
        for w in all_windows:
            if w["hwnd"] not in used_hwnds:
                selected.append(w)
                used_hwnds.add(w["hwnd"])
                if len(selected) >= max_count:
                    break

    return selected[:max_count]


def calculate_layout_slots(
    work_area: Tuple[int, int, int, int],
    count: int,
    layout_type: str = "split"
) -> List[Tuple[int, int, int, int]]:
    """
    Calculate dynamic window positions and sizes as fractions of the work area:
    Returns list of (x, y, width, height).
    """
    left, top, right, bottom = work_area
    total_w = right - left
    total_h = bottom - top

    if count == 2:
        if layout_type in ("horizontal", "top_bottom"):
            h1 = total_h // 2
            h2 = total_h - h1
            return [
                (left, top, total_w, h1),
                (left, top + h1, total_w, h2),
            ]
        else:
            # Side-by-side (default)
            w1 = total_w // 2
            w2 = total_w - w1
            return [
                (left, top, w1, total_h),
                (left + w1, top, w2, total_h),
            ]

    elif count == 3:
        if layout_type == "columns":
            w_col = total_w // 3
            return [
                (left, top, w_col, total_h),
                (left + w_col, top, w_col, total_h),
                (left + 2 * w_col, top, total_w - 2 * w_col, total_h),
            ]
        else:
            # 1 large on left (50%), 2 stacked on right (25% each)
            w_left = total_w // 2
            w_right = total_w - w_left
            h_top = total_h // 2
            h_bot = total_h - h_top
            return [
                (left, top, w_left, total_h),
                (left + w_left, top, w_right, h_top),
                (left + w_left, top + h_top, w_right, h_bot),
            ]

    elif count == 4:
        # 2x2 grid
        half_w = total_w // 2
        rem_w = total_w - half_w
        half_h = total_h // 2
        rem_h = total_h - half_h
        return [
            (left, top, half_w, half_h),
            (left + half_w, top, rem_w, half_h),
            (left, top + half_h, half_w, rem_h),
            (left + half_w, top + half_h, rem_w, rem_h),
        ]

    else:
        # 1 single window full screen
        return [(left, top, total_w, total_h)]


def verify_window_placement(
    hwnd: int,
    expected_x: int,
    expected_y: int,
    expected_w: int,
    expected_h: int
) -> Tuple[bool, str]:
    """
    Verify via Windows API that SetWindowPos actually repositioned and resized the window.
    Returns (success, diagnosis_reason).
    """
    if sys.platform != "win32":
        return (True, "OK")

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    if not user32.IsWindow(hwnd):
        return (False, "Identificador de janela inválido (aplicativo fechou ou não existe).")

    if user32.IsIconic(hwnd):
        return (False, "Janela permaneceu minimizada e não respondeu ao comando de restauração.")

    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    actual_w = rect.right - rect.left
    actual_h = rect.bottom - rect.top

    # Windows DWM has invisible borders/drop-shadows (~7-15px). Allow tolerance.
    x_diff = abs(rect.left - expected_x)
    y_diff = abs(rect.top - expected_y)
    w_diff = abs(actual_w - expected_w)
    h_diff = abs(actual_h - expected_h)

    if x_diff <= 25 and y_diff <= 25 and w_diff <= 35 and h_diff <= 35:
        return (True, "OK")

    # Placement failed — determine real cause
    last_err = kernel32.GetLastError()
    if last_err == 5:
        return (False, "Acesso negado: janela executando como Administrador (UAC elevado).")

    if actual_w > expected_w + 35 or actual_h > expected_h + 35:
        return (False, f"Janela restringida por tamanho mínimo interno ({actual_w}x{actual_h} vs pedido {expected_w}x{expected_h}).")

    return (False, f"Posição real divergente ({rect.left},{rect.top} {actual_w}x{actual_h} vs {expected_x},{expected_y} {expected_w}x{expected_h}).")


def tile_windows(
    count: int = 2,
    layout: str = "split",
    app_names: Optional[List[str]] = None,
    monitor_idx: int = 0,
) -> str:
    """Tile application windows in 2, 3, or 4 slots dynamically."""
    if task_manager.is_cancelled():
        return "Ação cancelada pelo usuário."

    if count not in (2, 3, 4):
        count = 2

    # Target monitor: where mouse is if monitor_idx <= 0, else target monitor work area
    if monitor_idx <= 0:
        work_area = get_mouse_monitor_work_area()
        monitor_desc = "onde o mouse está posicionado"
    else:
        work_area = get_target_monitor_work_area(monitor_idx)
        monitor_desc = f"{monitor_idx}"

    slots = calculate_layout_slots(work_area, count, layout)

    windows = match_windows_by_keywords(app_names or [], count, auto_launch=True)
    if not windows:
        return "Nenhuma janela de aplicativo elegível encontrada para organizar."

    if len(windows) < count:
        # Adjust count and recalculate if fewer windows were found
        count = len(windows)
        slots = calculate_layout_slots(work_area, count, layout)

    # Save previous positions for undo/restore
    previous_positions: List[Tuple[int, int, int, int, int]] = []
    _ensure_input_desktop()
    user32 = ctypes.windll.user32

    for w in windows:
        hwnd = w["hwnd"]
        l, t, r, b = get_window_rect(hwnd)
        prev_w = r - l
        prev_h = b - t
        previous_positions.append((hwnd, l, t, prev_w, prev_h))

    _layout_history.append(previous_positions)
    push_undo(
        label=f"Organização de {len(windows)} janelas",
        undo_fn=restore_previous_layout,
        resource_type="window_layout",
    )

    arranged_names = []
    warnings = []

    for i, (w, slot) in enumerate(zip(windows, slots)):
        if task_manager.is_cancelled():
            logger.info("tile_windows: TaskManager cancel detected during window repositioning.")
            return "Organização de janelas cancelada."

        hwnd = w["hwnd"]
        x, y, width, height = slot

        # If window is minimized or maximized, restore it to normal state first
        if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.05)

        user32.SetWindowPos(
            hwnd,
            0,
            int(x),
            int(y),
            int(width),
            int(height),
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )

        # Verify placement
        ok, diag = verify_window_placement(hwnd, int(x), int(y), int(width), int(height))
        if not ok:
            warnings.append(f"{w['title'][:20]}: {diag}")

        arranged_names.append(w["title"][:25])

    names_str = ", ".join(f"'{n}'" for n in arranged_names)
    msg = f"Tela dividida em {count} janelas ({names_str}) no monitor {monitor_desc}."
    if warnings:
        msg += " Avisos: " + "; ".join(warnings)
    return msg


def restore_previous_layout() -> str:
    """Restore windows to their exact positions before the last tiling operation."""
    if not _layout_history:
        return "Nenhum layout anterior de janelas registrado para restaurar."

    previous_positions = _layout_history.pop()
    _ensure_input_desktop()
    user32 = ctypes.windll.user32
    restored_count = 0

    for (hwnd, prev_x, prev_y, prev_w, prev_h) in previous_positions:
        if user32.IsWindow(hwnd):
            if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetWindowPos(
                hwnd,
                0,
                int(prev_x),
                int(prev_y),
                int(prev_w),
                int(prev_h),
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            restored_count += 1

    return f"Layout anterior restaurado com sucesso ({restored_count} janelas retornadas à posição original)."


def recover_offscreen_windows() -> str:
    """
    Locates any application windows positioned outside visible display bounds
    (e.g. from disconnected monitors) and repositions them safely into the primary work area.
    """
    if sys.platform != "win32":
        return "Recuperação de janelas suportada apenas no Windows."

    _ensure_input_desktop()
    user32 = ctypes.windll.user32

    # Get virtual screen metrics
    virt_left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    virt_top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    virt_w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    virt_h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    virt_right = virt_left + virt_w
    virt_bottom = virt_top + virt_h

    primary_work = get_target_monitor_work_area(1)
    p_left, p_top, p_right, p_bottom = primary_work

    all_windows = get_visible_windows()
    recovered: List[str] = []

    for w in all_windows:
        hwnd = w["hwnd"]
        l, t, r, b = get_window_rect(hwnd)

        # Check if window is completely or mostly outside the virtual desktop
        is_offscreen = (
            r < virt_left + 40
            or l > virt_right - 40
            or b < virt_top + 40
            or t > virt_bottom - 40
            or l < -3000
            or t < -3000
            or l > 8000
            or t > 8000
        )

        if is_offscreen:
            # Reposition inside primary work area
            new_w = min(1000, p_right - p_left - 100)
            new_h = min(700, p_bottom - p_top - 100)
            new_x = p_left + 50 + (len(recovered) * 30)
            new_y = p_top + 50 + (len(recovered) * 30)

            if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)

            user32.SetWindowPos(
                hwnd,
                0,
                int(new_x),
                int(new_y),
                int(new_w),
                int(new_h),
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            recovered.append(w["title"][:30])

    if not recovered:
        return "Todas as janelas já estão visíveis dentro dos monitores ativos."
    return f"Recuperadas {len(recovered)} janelas fora da tela: " + ", ".join(f"'{t}'" for t in recovered)


def execute_window_manager(params: Dict[str, Any]) -> str:
    """Main entrypoint for window_manager tool."""
    if sys.platform != "win32":
        return "Gerenciamento de janelas do desktop indisponível no celular."
    action = str(params.get("action", "tile")).lower().strip()

    if action == "tile":
        count = int(params.get("count", 2))
        layout = str(params.get("layout", "split")).lower().strip()
        app_names = params.get("app_names", [])
        monitor_idx = int(params.get("monitor", 0))
        return tile_windows(count=count, layout=layout, app_names=app_names, monitor_idx=monitor_idx)

    elif action in ("restore", "undo"):
        return restore_previous_layout()

    elif action in ("recover_offscreen", "recover"):
        return recover_offscreen_windows()

    elif action == "list_windows":
        windows = get_visible_windows()
        if not windows:
            return "Nenhuma janela visível encontrada."
        lines = [f"{i+1}. [{w.get('process_name', '')}] {w['title'][:45]} (pos: {w['rect'][0]},{w['rect'][1]})" for i, w in enumerate(windows[:12])]
        return "Janelas ativas no momento:\n" + "\n".join(lines)

    elif action == "list_monitors":
        mons = get_monitors()
        lines = [f"Monitor {m['index']}: {m['work']} {'(Principal)' if m['is_primary'] else ''}" for m in mons]
        return "Monitores detectados:\n" + "\n".join(lines)

    else:
        return f"Ação de janelas desconhecida: '{action}'. Use tile, restore, recover_offscreen, list_windows, ou list_monitors."


TOOL = {
    "name": "window_manager",
    "description": (
        "Organizes, tiles, and manages application windows on the desktop using native Windows APIs. "
        "Supports layouts of 2, 3, or 4 windows (split, columns, grid), multiple monitors, "
        "restoring previous layouts (undo), and recovering lost off-screen windows. "
        "Examples: 'divida a tela em duas, navegador e dashboard', 'organize 4 janelas em grade', "
        "'restaure as janelas', 'recupere janelas fora da tela'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "tile | restore | recover_offscreen | list_windows | list_monitors"
            },
            "count": {
                "type": "INTEGER",
                "description": "Number of windows to arrange (2, 3, or 4)"
            },
            "layout": {
                "type": "STRING",
                "description": "split (side-by-side or top/bottom) | grid (2x2) | columns (vertical)"
            },
            "app_names": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Optional list of application keywords to arrange, e.g. ['navegador', 'dashboard']"
            },
            "monitor": {
                "type": "INTEGER",
                "description": "Target monitor index (1, 2, ...). Default: 0 (monitor where mouse is)"
            }
        },
        "required": ["action"]
    },
    "handler": execute_window_manager,
}
