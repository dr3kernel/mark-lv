"""
tests/test_hud_mode_toggle.py — Validação do Botão de Controles e Recuperação do Modo Facial (Etapa 2D.4R.1).

Verificações obrigatórias:
1. win._ctrl_btn.isCheckable() retorna True.
2. Clicar no botão abre a gaveta de controles.
3. Clicar novamente fecha a gaveta de controles.
4. O botão _hud_btn alterna entre 'core' e 'face'.
5. A preferência de estilo é persistida pelo mecanismo existente.
6. O modo facial e o modo core conseguem renderizar sem exceções.
7. O botão de parada de emergência / interrupção continua funcional.
"""
from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QSize
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

from ui import MainWindow, JarvisUI
from memory.config_manager import get_hud_style, save_hud_style


@pytest.fixture(scope="module")
def qapp():
    """Garante que uma instância de QApplication exista para os testes de UI."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest_hud_test"])
    return app


@pytest.fixture
def main_window(qapp):
    """Cria uma instância de MainWindow para teste isolado."""
    win = MainWindow("face.png")
    win.show()
    try:
        yield win
    finally:
        win.close()


def test_ctrl_btn_properties_and_toggle_drawer(main_window):
    """Valida requisitos 1, 2 e 3: botão checkable e abertura/fechamento da gaveta."""
    win = main_window

    # 1. win._ctrl_btn.isCheckable() retorna True
    assert win._ctrl_btn.isCheckable() is True

    # Estado inicial: gaveta fechada
    win._ctrl_drawer.hide()
    win._ctrl_btn.setChecked(False)
    assert win._ctrl_drawer.isVisible() is False

    # 2. Clicar no botão abre a gaveta de controles
    win._ctrl_btn.click()
    assert win._ctrl_btn.isChecked() is True
    assert win._ctrl_drawer.isVisible() is True

    # 3. Clicar novamente fecha a gaveta de controles
    win._ctrl_btn.click()
    assert win._ctrl_btn.isChecked() is False
    assert win._ctrl_drawer.isVisible() is False


def test_hud_btn_toggle_and_persistence(main_window):
    """Valida requisitos 4 e 5: alternância entre core e face e persistência."""
    win = main_window

    # Abre a gaveta para expor _hud_btn
    win._ctrl_btn.setChecked(True)
    win._toggle_controls(True)

    persisted_styles = []

    def mock_save(style):
        persisted_styles.append(style)

    with patch("memory.config_manager.save_hud_style", side_effect=mock_save):
        # Caso 1: Se estiver em "core", alternar para "face"
        with patch("memory.config_manager.get_hud_style", return_value="core"):
            win._hud_btn.click()
            assert win.hud.hud_style == "face"
            assert "face" in persisted_styles

        # Caso 2: Se estiver em "face", alternar para "core"
        persisted_styles.clear()
        with patch("memory.config_manager.get_hud_style", return_value="face"):
            win._hud_btn.click()
            assert win.hud.hud_style == "core"
            assert "core" in persisted_styles


def test_hud_rendering_both_modes(main_window):
    """Valida requisito 6: renderização sem exceções tanto no modo facial quanto core."""
    win = main_window
    img = QImage(600, 600, QImage.Format.Format_ARGB32)
    win.hud.resize(QSize(600, 600))

    # Teste de renderização em modo 'face'
    win.hud.hud_style = "face"
    assert win.hud._avatar is not None, "HoloAvatar deve estar instanciado no HudCanvas"
    win.hud.render(img)

    # Teste de renderização em modo 'core'
    win.hud.hud_style = "core"
    win.hud.render(img)


def test_emergency_stop_btn_functional(main_window):
    """Valida requisito 7: o botão de interrupção/parada continua funcionando."""
    win = main_window
    assert hasattr(win, "_stop_btn")
    assert win._stop_btn is not None

    with patch("core.task_manager.stop_all") as mock_stop:
        win._stop_btn.click()
        assert mock_stop.called, "Clique em _stop_btn deve chamar task_manager.stop_all"
        args, kwargs = mock_stop.call_args
        assert "Botão da interface" in kwargs.get("reason", "")
