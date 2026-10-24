"""
tests/test_headless_boot.py — Validação do boot em Modo Headless.

Verifica se o HeadlessUI cumpre o contrato do JarvisLive, se o boot do JARVIS
acontece sem levantar erros com PyQt6, sounddevice e pyautogui bloqueados,
e se as ações só-PC respondem graciosamente que estão indisponíveis no celular.
"""
from __future__ import annotations

import inspect
import sys
import types
from unittest.mock import MagicMock, patch
import pytest

from core.headless_ui import HeadlessUI


def test_headless_ui_contract():
    """Garante que HeadlessUI implementa todos os métodos e atributos exigidos pelo JarvisLive."""
    ui = HeadlessUI()

    # Atributos essenciais
    assert ui.muted is False
    assert ui.current_file is None
    assert hasattr(ui, "_win")
    assert ui._win._ready is True
    assert hasattr(ui, "root")

    # Métodos visuais (devem ser no-ops sem levantar exceção)
    ui.set_state("LISTENING")
    ui.push_visemes([("AA", 0.1)])
    ui.clear_visemes()
    ui.set_audio_level(0.75)
    ui.show_content("sample data")
    ui.stop_video()
    ui.restore_window()
    ui.set_clap_status(True, True)
    ui.notify_phone_connected()
    ui.prompt_reconfig()
    ui.stop_camera_stream()
    assert ui.start_camera_stream() is False

    # write_log deve funcionar normalmente
    ui.write_log("SYS: Test log in headless")


def test_headless_ui_show_confirm_denies_by_default():
    """Garante que show_confirm nega por padrão em modo headless para segurança."""
    ui = HeadlessUI()
    with patch("core.confirm.resolve") as mock_resolve:
        ui.show_confirm("Apagar disco", "Formatar partição")
        mock_resolve.assert_called_once_with(False)


def test_headless_ui_wait_for_api_key_validates():
    """Garante que wait_for_api_key levanta erro sem UI se a chave estiver vazia."""
    ui = HeadlessUI()
    with patch("memory.config_manager.is_configured", return_value=False):
        with pytest.raises(RuntimeError, match="Chave Gemini API não configurada"):
            ui.wait_for_api_key()

    with patch("memory.config_manager.is_configured", return_value=True):
        ui.wait_for_api_key()  # Não deve levantar erro


def test_headless_boot_with_blocked_pc_libraries():
    """
    Simula um ambiente mobile/Termux bloqueando PyQt6, sounddevice e pyautogui via ImportError,
    provando que o boot headless inicializa o JarvisLive sem falhas.
    """
    # Isola o teste injetando HeadlessUI no sys.modules["ui"]
    ui_stub = types.ModuleType("ui")
    ui_stub.JarvisUI = HeadlessUI

    with patch.dict(sys.modules, {"ui": ui_stub}):
        # Mock de sounddevice dummy como feito em headless.py
        class DummySD(types.ModuleType):
            InputStream = MagicMock()
            RawOutputStream = MagicMock()
            default = types.SimpleNamespace(device=[None, None], samplerate=16000)
            CallbackStop = Exception
            CallbackAbort = Exception
            PortAudioError = Exception

            @staticmethod
            def query_devices(*args, **kwargs):
                return []

        # Simula ausência de PyQt6 levantando ImportError em novas importações
        orig_import = __import__

        def guarded_import(name, *args, **kwargs):
            if name in ("PyQt6", "PyQt6.QtCore", "PyQt6.QtGui", "PyQt6.QtWidgets"):
                raise ImportError(f"No module named '{name}' (simulado para teste mobile)")
            return orig_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guarded_import):
            with patch.dict(sys.modules, {"sounddevice": DummySD("sounddevice")}):
                from headless import create_headless_jarvis

                jarvis = create_headless_jarvis(check_key=False)

                # Verifica que os recursos pesados de desktop foram devidamente desativados
                assert jarvis._wake_enabled is False
                assert jarvis._awake is True
                assert jarvis._wake_detector is None
                assert jarvis._clap_detector is None
                assert jarvis._stop_detector is None
                assert jarvis.ui is not None
                assert isinstance(jarvis.ui, HeadlessUI)

                # Verifica que os métodos de áudio foram substituídos por corrotinas assíncronas
                assert inspect.iscoroutinefunction(jarvis._listen_audio)
                assert inspect.iscoroutinefunction(jarvis._play_audio)


def test_pc_only_actions_return_unavailable():
    """Verifica que as ações que dependem de desktop informam indisponibilidade no mobile."""
    # 1. computer_control sem pyautogui
    from actions.computer_control import computer_control
    with patch("actions.computer_control._PYAUTOGUI", False):
        res = computer_control({"action": "click", "x": 100, "y": 100})
        assert "indisponível no celular" in res.lower()

    # 2. browser_control sem playwright
    from actions.browser_control import browser_control
    with patch("actions.browser_control._PLAYWRIGHT_OK", False):
        res = browser_control({"action": "go_to", "url": "https://google.com"})
        assert "indisponível no celular" in res.lower()

    # 3. window_manager fora do Windows
    from actions.window_manager import execute_window_manager
    with patch("sys.platform", "linux"):
        res = execute_window_manager({"action": "tile"})
        assert "indisponível no celular" in res.lower()

    # 4. send_message sem pyautogui
    from actions.send_message import send_message
    with patch("actions.send_message._PYAUTOGUI", False):
        res = send_message({"platform": "whatsapp", "receiver": "João", "message": "Olá"})
        assert "indisponível no celular" in res.lower()

    # 5. system_monitor sem psutil
    from actions.system_monitor import get_system_status
    with patch("actions.system_monitor._PSUTIL_OK", False):
        status = get_system_status()
        assert "indisponível no celular" in status["status"].lower()
