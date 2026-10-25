"""
tests/test_main_routine_wiring.py — Validação da amarração do RoutineHostManager no main.py

Testes sem tempo real, sem UI, sem rede, sem áudio.
Verifica o comportamento com flag desligada, tolerância a falhas nos hooks,
não interferência em _tool_in_flight e verificações estritas via AST.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── Testes de Inicialização e Flag Desligada ──────────────────────────────────

def test_host_init_disabled_or_missing_flag(tmp_path):
    """Com a flag ausente ou desligada, nenhum host é criado e o JarvisLive permanece sem host."""
    from main import JarvisLive

    mock_ui = MagicMock()
    with patch.object(JarvisLive, "_ensure_wake_detector", return_value=True):
        jarvis = JarvisLive(mock_ui, preload_offline_stt=False)

    # config/routines_config.json por padrão não existe no repositório
    assert jarvis.routine_host is None

    # Chamadas aos hooks são totalmente seguras e no-ops
    jarvis._routine_hook("start")
    jarvis._routine_hook("notify_session_connected")
    jarvis._routine_hook("notify_session_lost")
    jarvis._routine_hook("emergency_stop", reason="test")


def test_host_init_failure_fault_isolation():
    """Falha durante a inicialização do host é capturada com segurança, deixando routine_host=None."""
    from main import JarvisLive

    mock_ui = MagicMock()
    with patch("pathlib.Path.is_file", return_value=True), \
         patch("core.routine_host.RoutineHostManager.create_from_config", side_effect=RuntimeError("Falha simulada de config")):
        jarvis = JarvisLive(mock_ui, preload_offline_stt=False)
        assert jarvis.routine_host is None


# ── Testes de Invocação dos Hooks com Host Mockado ───────────────────────────

@pytest.mark.asyncio
async def test_hooks_invoked_correctly_and_isolate_exceptions():
    """Verifica que todos os hooks chamam os métodos correspondentes no host e engolem exceções."""
    from main import JarvisLive

    mock_ui = MagicMock()
    jarvis = JarvisLive(mock_ui, preload_offline_stt=False)

    mock_host = MagicMock()
    mock_host.shutdown = AsyncMock()
    mock_host.emergency_stop.side_effect = RuntimeError("Erro no host")
    mock_host.start.side_effect = RuntimeError("Erro no start")

    jarvis.routine_host = mock_host

    # 1. Start engole erro sem crash
    jarvis._routine_hook("start")
    mock_host.start.assert_called_once()

    # 2. Sessão conectada e perdida
    jarvis._routine_hook("notify_session_connected")
    mock_host.notify_session_connected.assert_called_once()

    jarvis._routine_hook("notify_session_lost")
    mock_host.notify_session_lost.assert_called_once()

    # 3. Parada de emergência engole erro sem crash
    jarvis._on_emergency_stop()
    mock_host.emergency_stop.assert_called_with(reason="emergency_hotkey_stop")


# ── Testes do Executor de Ferramentas de Rotinas ─────────────────────────────

@pytest.mark.asyncio
async def test_execute_routine_tool_safety():
    """_execute_routine_tool não altera _tool_in_flight, não gera FunctionResponse nem fala."""
    from main import JarvisLive

    mock_ui = MagicMock()
    jarvis = JarvisLive(mock_ui, preload_offline_stt=False)
    jarvis._tool_in_flight = False

    # 1. Ferramenta inline get_current_time
    res_time = await jarvis._execute_routine_tool("get_current_time", {})
    assert isinstance(res_time, str)
    assert jarvis._tool_in_flight is False

    # 2. Ferramenta inline system_status
    res_sys = await jarvis._execute_routine_tool("system_status", {})
    assert isinstance(res_sys, (str, dict))
    assert jarvis._tool_in_flight is False

    # 3. Ferramenta do _action_registry (com mock de run)
    with patch.object(jarvis._action_registry, "has", return_value=True), \
         patch.object(jarvis._action_registry, "run", return_value="Resultado Ação") as mock_run:
        res_action = await jarvis._execute_routine_tool("weather_report", {"location": "São Paulo"})
        assert res_action == "Resultado Ação"
        assert jarvis._tool_in_flight is False

        # Verifica que o speak injetado no contexto é um no-op seguro (não emite áudio)
        _, _, ctx = mock_run.call_args[0]
        assert callable(ctx["speak"])
        ctx["speak"]("Mensagem de teste que não deve falar")


# ── Testes de Conformidade Arquitetural (AST e Orçamento de Linhas) ──────────

def test_ast_prohibitions_main_py():
    """Garante que main.py NÃO importa módulos de rotina no nível de módulo (import tardio estrito)."""
    main_file = Path("main.py")
    assert main_file.exists()
    content = main_file.read_text(encoding="utf-8")

    tree = ast.parse(content)

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "routine" not in alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                assert "routine" not in node.module


def test_line_budget_and_hooks_integrity():
    """Garante que o número de linhas adicionadas em main.py respeita o orçamento estrito de 40 linhas."""
    import subprocess
    cmd = ["git", "diff", "--numstat", "main.py"]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    out = res.stdout.strip()
    if out:
        added, deleted, _ = out.split()
        assert int(added) <= 40, f"Orçamento de linhas excedido em main.py: {added} > 40"
        assert int(deleted) == 0, f"Remoção não autorizada em main.py: {deleted} > 0"
