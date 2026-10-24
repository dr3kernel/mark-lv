"""
core/headless_ui.py — Null-object UI interface for JARVIS Headless Mode (Termux / Mobile / Server).

Permite que o JARVIS inicialize e execute em segundo plano sem qualquer dependência
de display gráfico (X11/Wayland/PyQt6/Qt). Todas as operações visuais são no-ops,
e as confirmações irreversíveis são negadas por padrão para garantir a segurança.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional
from core.logger import get_logger

logger = get_logger("jarvis.headless")


class _DummyRoot:
    def mainloop(self) -> None:
        pass

    def protocol(self, *args, **kwargs) -> None:
        pass


class _DummyWin:
    _ready: bool = True

    def activateWindow(self) -> None:
        pass

    def raise_(self) -> None:
        pass


class HeadlessUI:
    """Null-object implementation of the UI contract expected by JarvisLive."""

    def __init__(self, face_path: str = "face.png", size: Any = None) -> None:
        self.muted: bool = False
        self.current_file: Optional[str] = None
        self._win: _DummyWin = _DummyWin()
        self.root: _DummyRoot = _DummyRoot()

        # Callbacks binded by JarvisLive during boot
        self.on_push_to_talk: Optional[Callable] = None
        self.ptt_hold: Optional[Callable] = None
        self.on_text_command: Optional[Callable] = None
        self.on_remote_clicked: Optional[Callable] = None
        self.on_interrupt: Optional[Callable] = None
        self.on_voice_change: Optional[Callable] = None
        self.on_audio_device_change: Optional[Callable] = None
        self.get_plugins: Optional[Callable] = None
        self.get_plugin_settings: Optional[Callable] = None
        self.request_say: Optional[Callable] = None
        self.wake_is_ready: Optional[Callable] = None
        self.wake_get_state: Optional[Callable] = None
        self.on_wake_toggle: Optional[Callable] = None
        self.on_wake_manual: Optional[Callable] = None
        self.on_wake_install: Optional[Callable] = None
        self.on_clap_toggle: Optional[Callable] = None

    def write_log(self, text: str) -> None:
        """Route activity log messages to the standard logger and console."""
        logger.info(text)
        print(f"[JARVIS] {text}")

    def set_state(self, state: str) -> None:
        """Track state transitions without graphical animation."""
        logger.debug(f"[HeadlessUI] State: {state}")

    def push_visemes(self, visemes: Any) -> None:
        """No-op: Visemes / mouth movements are ignored in headless mode."""
        pass

    def clear_visemes(self) -> None:
        """No-op: Visemes / mouth movements are ignored in headless mode."""
        pass

    def set_audio_level(self, level: float) -> None:
        """No-op: VU meter / audio levels are ignored in headless mode."""
        pass

    def show_confirm(self, title: str, detail: str) -> None:
        """
        Deny by default in headless mode.
        Irreversible actions must never execute without explicit user approval.
        """
        logger.warning(
            f"[HeadlessUI] Confirmation requested: '{title}' ({detail}) — "
            "Action auto-denied in headless mode for security."
        )
        try:
            from core import confirm
            confirm.resolve(False)
        except Exception as e:
            logger.debug(f"[HeadlessUI] confirm.resolve error: {e}")

    def hide_confirm(self) -> None:
        """No-op: Banner removal."""
        pass

    def show_content(self, data: Any, mime_type: Optional[str] = None) -> None:
        """No-op: Content preview ignored in headless mode."""
        logger.debug(f"[HeadlessUI] show_content (mime={mime_type})")

    def start_camera_stream(self) -> bool:
        """Camera stream is unavailable in headless mode."""
        logger.debug("[HeadlessUI] start_camera_stream called (unavailable)")
        return False

    def stop_camera_stream(self) -> None:
        """No-op."""
        pass

    def stop_video(self) -> None:
        """No-op: Video playback on HUD ignored in headless mode."""
        pass

    def restore_window(self) -> None:
        """No-op: No desktop window to restore."""
        pass

    def set_clap_status(self, enabled: bool, healthy: bool) -> None:
        """No-op: Clap detector status."""
        pass

    def notify_phone_connected(self) -> None:
        """Log phone connection event."""
        logger.info("[HeadlessUI] Remote phone connected via dashboard.")

    def prompt_reconfig(self) -> None:
        """No-op."""
        pass

    def wait_for_api_key(self) -> None:
        """
        Validate API key existence in headless mode.
        Raises RuntimeError instead of opening a visual input dialog.
        """
        from memory.config_manager import is_configured
        if not is_configured():
            msg = (
                "Chave Gemini API não configurada.\n"
                "Configure 'gemini_api_key' no arquivo config/api_keys.json antes de iniciar o modo headless."
            )
            print(f"\n❌ ERRO: {msg}\n")
            raise RuntimeError(msg)

    def mainloop(self) -> None:
        """No-op: In headless mode, the event loop is driven by asyncio."""
        pass
