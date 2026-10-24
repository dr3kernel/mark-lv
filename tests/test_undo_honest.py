"""
tests/test_undo_honest.py — Tests for honest undo, tab closing, and irreversible actions (Parte B).
"""

import threading
import pytest
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch

from core import undo
from core.task_manager import Task, TaskState, create_task
from actions import file_controller, browser_control, send_message


@pytest.fixture(autouse=True)
def clean_undo_stack():
    """Clear undo stack before and after every test."""
    undo.clear()
    yield
    undo.clear()


def test_open_and_close_specific_tab():
    """'Fechar' deve fechar SOMENTE a aba criada pela tarefa, mantendo as demais, e verificar o resultado."""
    # Simulate Playwright Page objects
    page_existing = MagicMock()
    page_existing.is_closed.return_value = False

    page_new = MagicMock()
    is_closed_state = [False]
    page_new.is_closed.side_effect = lambda: is_closed_state[0]

    async def fake_close():
        is_closed_state[0] = True

    page_new.close = AsyncMock(side_effect=fake_close)

    mock_context = MagicMock()
    mock_context.pages = [page_existing, page_new]
    page_existing.context = mock_context
    page_new.context = mock_context

    session = browser_control._BrowserSession("chrome")
    session._page = page_new

    # Closing the specific tab created by task
    import asyncio
    loop = asyncio.new_event_loop()
    try:
        res = loop.run_until_complete(session.close_specific_tab(page_new))
        assert "Tab closed." in res or "fechada" in res.lower()
        # Verify page_new was closed and verified
        page_new.close.assert_called_once()
        assert page_new.is_closed() is True
        # Verify page_existing was NEVER closed
        page_existing.close.assert_not_called()
    finally:
        loop.close()


def test_undo_file_movement(tmp_path):
    """Desfazer movimentação deve devolver o arquivo para o local de origem."""
    src_dir = tmp_path / "source"
    dst_dir = tmp_path / "destination"
    src_dir.mkdir()
    dst_dir.mkdir()

    test_file = src_dir / "test_doc.txt"
    test_file.write_text("JARVIS critical content", encoding="utf-8")

    # Move file using file_controller
    res_move = file_controller.move_file(str(test_file), destination=str(dst_dir))
    assert "Moved:" in res_move
    moved_file = dst_dir / "test_doc.txt"
    assert moved_file.exists()
    assert not test_file.exists()

    # Verify undo was registered with resource tracking
    entry = undo.peek_entry()
    assert entry is not None
    assert entry.resource_type == "file"
    assert entry.reversible is True

    # Perform undo
    res_undo = undo.undo_last()
    assert "Undone:" in res_undo
    assert test_file.exists()
    assert test_file.read_text(encoding="utf-8") == "JARVIS critical content"
    assert not moved_file.exists()


def test_undo_config_change():
    """Desfazer alteração de configuração restaura o valor anterior."""
    current_config = {"system_volume": 80}

    def set_config(val):
        current_config["system_volume"] = val
        return f"Volume set to {val}"

    # Change config from 80 to 30
    old_val = current_config["system_volume"]
    new_val = 30
    set_config(new_val)
    assert current_config["system_volume"] == 30

    # Register in undo with resource tracking
    undo.register_config_changed(
        key="system_volume",
        old_val=old_val,
        new_val=new_val,
        restore_fn=lambda: set_config(old_val),
    )

    entry = undo.peek_entry()
    assert entry.resource_type == "config"
    assert entry.resource_id == "system_volume"
    assert entry.restore_info["old_value"] == 80

    # Undo config change
    res_undo = undo.undo_last()
    assert "Undone:" in res_undo
    assert current_config["system_volume"] == 80


def test_refuse_undo_sent_message():
    """Mensagem enviada não é reversível: JARVIS deve recusar honestamente e nunca prometer desfazer."""
    undo.register_irreversible(
        action_name="send_message",
        target="Alice (WhatsApp)",
        message="Aviso urgente",
    )

    entry = undo.peek_entry()
    assert entry is not None
    assert entry.resource_type == "message"
    assert entry.reversible is False

    # Attempt to undo
    res_undo = undo.undo_last()
    assert "não é reversível" in res_undo.lower()
    assert "não pode desfazer" in res_undo.lower()
    # Must not claim it undone
    assert "Undone:" not in res_undo


def test_task_outcome_reporting():
    """Toda tarefa informa o desfecho entre: concluída, cancelada, revertida ou parcial."""
    # 1. Concluída
    t1 = create_task("tarefa_ok", steps=["s1", "s2"])
    t1.start()
    t1.steps[0].complete()
    t1.steps[1].complete()
    t1.complete("Operação bem-sucedida")
    assert t1.get_outcome()["desfecho"] == "concluída"
    assert "concluída" in t1.format_outcome()

    # 2. Cancelada
    t2 = create_task("tarefa_canc", steps=["s1", "s2"])
    t2.start()
    t2.cancel("Interrompido pelo usuário")
    assert t2.get_outcome()["desfecho"] == "cancelada"
    assert "cancelada" in t2.format_outcome()

    # 3. Revertida
    t3 = create_task("tarefa_rev", steps=["s1"])
    t3.start()
    t3.revert("Estado restaurado")
    assert t3.get_outcome()["desfecho"] == "revertida"
    assert "revertida" in t3.format_outcome()

    # 4. Parcial
    t4 = create_task("tarefa_part", steps=["s1", "s2"])
    t4.start()
    t4.steps[0].complete()
    t4.partial("Falha na etapa final")
    assert t4.get_outcome()["desfecho"] == "parcial"
    assert "parcial" in t4.format_outcome()
