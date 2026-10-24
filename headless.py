#!/usr/bin/env python3
"""
headless.py — Ponto de entrada do JARVIS em Modo Headless (Lite / Mobile / Servidor).

Inicia o motor JarvisLive com HeadlessUI e Dashboard Web integrado, sem carregar
PyQt6, ui.py, sounddevice ou dependências gráficas/automações de desktop no caminho de boot.
"""
from __future__ import annotations

import asyncio
import os
import platform
import sys
import types
from pathlib import Path

# ── 1. Forçar NO_WINDOW em subprocessos no Windows ─────────────────────────────
if platform.system() == "Windows":
    import subprocess
    _OrigPopen = subprocess.Popen

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)
            super().__init__(args, **kw)

    subprocess.Popen = _Popen

# ── 2. Garantir saída UTF-8 no console ─────────────────────────────────────────
for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ── 3. Interceptação pré-boot: bloquear PyQt6, ui.py e drivers de áudio ──────
from core.headless_ui import HeadlessUI

# Injeta módulo dummy 'ui' para que main.py nunca carregue ui.py nem PyQt6
ui_mock = types.ModuleType("ui")
ui_mock.JarvisUI = HeadlessUI
sys.modules["ui"] = ui_mock

# Bloqueia carregamento do PyQt6 caso qualquer módulo tente acessá-lo
if "PyQt6" not in sys.modules:
    pyqt6_mock = types.ModuleType("PyQt6")
    sys.modules["PyQt6"] = pyqt6_mock

# Mock para sounddevice no boot headless (não inicializa PortAudio nem hardware físico)
class _HeadlessAudioStream:
    def __init__(self, *args, **kwargs):
        self.active = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass

    def write(self, data):
        pass

    def read(self, frames):
        return (b"\x00" * (frames * 2), False)


class _HeadlessSoundDevice(types.ModuleType):
    InputStream = _HeadlessAudioStream
    OutputStream = _HeadlessAudioStream
    RawOutputStream = _HeadlessAudioStream
    RawInputStream = _HeadlessAudioStream
    default = types.SimpleNamespace(device=[None, None], samplerate=16000)
    CallbackStop = type("CallbackStop", (Exception,), {})
    CallbackAbort = type("CallbackAbort", (Exception,), {})
    PortAudioError = type("PortAudioError", (Exception,), {})

    @staticmethod
    def query_devices(*args, **kwargs):
        return []

    @staticmethod
    def query_hostapis(*args, **kwargs):
        return []

    @staticmethod
    def stop():
        pass


sys.modules["sounddevice"] = _HeadlessSoundDevice("sounddevice")

# Mock para pyautogui no boot headless
class _HeadlessPyAutoGUI(types.ModuleType):
    FAILSAFE = False
    PAUSE = 0.05

    @staticmethod
    def size():
        return (1920, 1080)

    @staticmethod
    def position():
        return (0, 0)


sys.modules["pyautogui"] = _HeadlessPyAutoGUI("pyautogui")

# ── 4. Importação segura do JarvisLive ─────────────────────────────────────────
from main import JarvisLive, setup_logger, ensure_single_instance


def validate_api_key() -> None:
    """Valida a existência da chave Gemini na configuração sem abrir diálogo visual."""
    from memory.config_manager import is_configured
    if not is_configured():
        print("\n❌ ERRO FATAL: Chave Gemini API não encontrada ou inválida.")
        print("Configure 'gemini_api_key' no arquivo config/api_keys.json antes de iniciar o JARVIS em modo headless.\n")
        sys.exit(1)


def create_headless_jarvis(check_key: bool = False) -> JarvisLive:
    """Cria e configura uma instância do JarvisLive pronta para rodar sem interface."""
    if check_key:
        validate_api_key()

    ui = HeadlessUI()
    jarvis = JarvisLive(ui)

    # Desativações obrigatórias para modo headless / mobile
    # 1. Avatar: já inexistente no HeadlessUI
    # 2. Wake word local: desativado (fica sempre acordado esperando comandos)
    jarvis._wake_enabled = False
    jarvis._awake = True
    jarvis._wake_detector = None

    # 3. Detector de palmas: desativado
    if hasattr(jarvis, "_clap_detector") and jarvis._clap_detector:
        try:
            jarvis._clap_detector.stop()
        except Exception:
            pass
    jarvis._clap_detector = None

    # 4. Stop detector com faster-whisper local: desativado
    if hasattr(jarvis, "_stop_detector") and jarvis._stop_detector:
        try:
            jarvis._stop_detector.stop()
        except Exception:
            pass
    jarvis._stop_detector = None

    # 5. Entrada e saída de áudio física local: redirecionadas para o navegador/dashboard
    async def _headless_listen_audio():
        # Áudio de voz é transmitido pelo microfone do celular via _relay_phone_audio
        while True:
            await asyncio.sleep(1)

    async def _headless_play_audio():
        # Drena fila de resposta para manter estado speaking sincronizado
        while True:
            try:
                chunk = await asyncio.wait_for(jarvis.audio_in_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                if jarvis._is_speaking and jarvis.audio_in_queue.empty():
                    jarvis.set_speaking(False)
            except Exception:
                await asyncio.sleep(0.1)

    jarvis._listen_audio = _headless_listen_audio
    jarvis._play_audio = _headless_play_audio

    return jarvis


def main() -> None:
    setup_logger()
    validate_api_key()

    if not ensure_single_instance("JARVIS_MARK_LV_HEADLESS"):
        print("[JARVIS] Outra instância headless já está em execução. Encerrando.")
        return

    print("=" * 62)
    print("  J.A.R.V.I.S — MODO HEADLESS (Lite / Servidor / Mobile)")
    print("  • Interface gráfica: DESATIVADA")
    print("  • Microfone local:   DESATIVADO (usando áudio do Dashboard)")
    print("  • Dashboard Web:     ATIVO")
    print("=" * 62)

    jarvis = create_headless_jarvis(check_key=False)
    try:
        asyncio.run(jarvis.run())
    except KeyboardInterrupt:
        print("\n👋 Encerrando JARVIS Headless...")


if __name__ == "__main__":
    main()
