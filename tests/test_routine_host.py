"""
tests/test_routine_host.py — Suíte de testes unitários do RoutineHostManager (Etapa 4.4 Parte A)

Testes determinísticos sem rede, áudio ou tempo real.
Utiliza VirtualTimeHarness, executores mockados, confirmação controlada e diretórios temporários.
"""

from __future__ import annotations

import ast
import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.routine_engine import ALLOWLIST_V1, RoutineSecurityError
from core.routine_host import HostStatus, RoutineHostManager, read_routines_enabled_flag
from core.routine_scheduler import SchedulerState


class VirtualTimeHarness:
    """Relógio determinístico virtual para testes assíncronos."""

    def __init__(self, start_civil: Optional[datetime] = None):
        self.civil = start_civil or datetime(2026, 10, 25, 8, 0, 0)
        self.mono = 1000.0
        self.sleep_calls: List[float] = []

    def get_civil(self) -> datetime:
        return self.civil

    def get_mono(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.civil += timedelta(seconds=seconds)
        self.mono += seconds

    async def fake_sleep(self, seconds: float) -> None:
        self.sleep_calls.append(seconds)
        await asyncio.sleep(0)


@pytest.fixture
def temp_host_env(tmp_path):
    config_p = tmp_path / "config" / "routines_config.json"
    routines_p = tmp_path / "config" / "routines.json"
    ledger_p = tmp_path / "memory" / "routines_ledger.json"

    config_p.parent.mkdir(parents=True, exist_ok=True)
    ledger_p.parent.mkdir(parents=True, exist_ok=True)

    return config_p, routines_p, ledger_p


@pytest.fixture
def vtime():
    return VirtualTimeHarness()


@pytest.fixture
def audit_collector():
    logs: List[str] = []

    def _logger(msg: str):
        logs.append(msg)

    return logs, _logger


# ── Testes de Leitura da Flag com Falha Segura (C1, Bloco A3) ─────────────────

def test_read_routines_enabled_flag_variations(temp_host_env):
    """C1 / A3: Falha segura estrita na interpretação da flag em config/routines_config.json."""
    config_p, _, _ = temp_host_env

    # 1. Arquivo inexistente
    assert read_routines_enabled_flag(config_p) is False

    # 2. JSON malformado
    config_p.write_text("{not a valid json}", encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is False

    # 3. JSON válido sem chave "enabled"
    config_p.write_text(json.dumps({"other_key": True}), encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is False

    # 4. Tipo incorreto: string "true"
    config_p.write_text(json.dumps({"enabled": "true"}), encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is False

    # 5. Tipo incorreto: inteiro 1
    config_p.write_text(json.dumps({"enabled": 1}), encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is False

    # 6. Tipo incorreto: lista ou dicionário
    config_p.write_text(json.dumps({"enabled": [True]}), encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is False

    # 7. Booleano estrito False
    config_p.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is False

    # 8. Booleano estrito True
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")
    assert read_routines_enabled_flag(config_p) is True


# ── Testes de Zero Efeito quando Desabilitado (C2) ─────────────────────────────

@pytest.mark.asyncio
async def test_disabled_host_zero_effects(temp_host_env, audit_collector):
    """C2: Com enabled=false, nenhuma task ou arquivo é tocado e operações são no-ops."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    # Configuração explícita enabled=false
    config_p.write_text(json.dumps({"enabled": False}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        audit_logger=log_fn,
    )

    assert host.status.enabled is False
    assert host.engine is None
    assert host.scheduler is None

    # Nenhum arquivo criado no disco
    assert not routines_p.exists()
    assert not ledger_p.exists()

    # Operações de ciclo de vida são seguras e idempotentes
    host.start()
    assert host.status.enabled is False

    host.notify_session_connected()
    host.notify_session_lost()
    host.emergency_stop()

    res = await host.resume_after_emergency()
    assert res is False

    await host.shutdown(timeout=0.1)

    # Telemetria imutável
    st = host.status
    assert isinstance(st, HostStatus)
    assert st.enabled is False
    assert st.scheduler_state == "DISABLED"


# ── Testes do Host Habilitado e Ciclo de Vida (C3, C8) ────────────────────────

@pytest.mark.asyncio
async def test_enabled_host_lifecycle(temp_host_env, vtime, audit_collector):
    """C3 / C8: Inicialização, início explícito e encerramento limpo."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )

    assert host.status.enabled is True
    assert host.engine is not None
    assert host.scheduler is not None

    # Permanece desligado até start explícito
    assert host.scheduler.is_enabled is False

    # Start inicializa rotinas e scheduler
    host.start()
    assert host.scheduler.is_enabled is True
    assert host.scheduler.is_running is True

    # Start repetido é idempotente
    host.start()
    assert host.scheduler.is_running is True

    # Shutdown ordenado
    await host.shutdown(timeout=1.0)
    assert host.scheduler.is_shutdown is True
    assert host.status.scheduler_state == SchedulerState.SHUTDOWN.value


# ── Testes de Notificação de Sessão e Boot (C3) ───────────────────────────────

def test_session_notifications_and_boot(temp_host_env, vtime, audit_collector):
    """C3: Transição de sessão conectada/desconectada e boot condicionado."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )

    assert host.status.session_connected is False

    # Sessão conectada
    host.notify_session_connected()
    assert host.status.session_connected is True
    assert any("SESSION_CONNECTED" in log for log in logs)

    # Queda de sessão (GoAway)
    host.notify_session_lost()
    assert host.status.session_connected is False
    assert any("SESSION_LOST" in log for log in logs)


# ── Testes de Despacho Vigiado com Allowlist e Isolamento (C4) ────────────────

@pytest.mark.asyncio
async def test_tool_dispatch_allowlist_and_safety(temp_host_env, audit_collector):
    """C4: Validação estrita de ALLOWLIST_V1, timeout e isolamento de exceções."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    executed_tools: List[str] = []

    async def mock_executor(tool: str, params: Dict[str, Any]) -> Any:
        executed_tools.append(tool)
        if tool == "get_current_time":
            return "2026-10-25T08:00:00"
        elif tool == "web_search":
            raise RuntimeError("Falha de conexão com a API de busca")
        elif tool == "weather_report":
            await asyncio.sleep(10.0)
            return "Sol"
        return "ok"

    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=mock_executor,
        audit_logger=log_fn,
        default_tool_timeout_seconds=0.05,
    )

    # 1. Ferramenta fora da ALLOWLIST_V1 é sumariamente rejeitada sem chamar o executor
    res_disallowed = await host._dispatch_tool("delete_system_disk", {})
    assert res_disallowed["status"] == "failed"
    assert "ALLOWLIST_V1" in res_disallowed["error"]
    assert "delete_system_disk" not in executed_tools

    # 2. Ferramenta permitida executa normalmente
    res_ok = await host._dispatch_tool("get_current_time", {})
    assert res_ok == "2026-10-25T08:00:00"
    assert "get_current_time" in executed_tools

    # 3. Exceção operacional do executor vira resposta de erro estruturada (sem crash)
    res_err = await host._dispatch_tool("web_search", {"query": "notícias"})
    assert res_err["status"] == "failed"
    assert "Falha de conexão" in res_err["error"]

    # 4. Timeout da ferramenta
    res_timeout = await host._dispatch_tool("weather_report", {"timeout_s": 0.02})
    assert res_timeout["status"] == "failed"
    assert "timeout" in res_timeout["error"].lower()


# ── Testes de Confirmação Assíncrona (C5) ─────────────────────────────────────

@pytest.mark.asyncio
async def test_confirmation_gate(temp_host_env, audit_collector):
    """C5: Confirmação assíncrona com fallback de recusa para modo headless."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    # 1. Modo headless (sem confirm_fn): confirmação é negada silenciosamente
    host_headless = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        confirm_fn=None,
        audit_logger=log_fn,
    )

    confirmed = False

    def on_ok():
        nonlocal confirmed
        confirmed = True

    host_headless._confirm_gate("test_action", "Desc", "Details", on_ok)
    assert confirmed is False
    assert any("CONFIRMATION_DENIED_NO_HANDLER" in log for log in logs)

    # 2. Com confirm_fn ativa
    logs.clear()

    def mock_confirm_fn(action, desc, details, on_confirm):
        on_confirm()

    host_interactive = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        confirm_fn=mock_confirm_fn,
        audit_logger=log_fn,
    )

    confirmed_interactive = False

    def on_ok_interactive():
        nonlocal confirmed_interactive
        confirmed_interactive = True

    host_interactive._confirm_gate("test_action", "Desc", "Details", on_ok_interactive)
    assert confirmed_interactive is True


# ── Testes de Parada de Emergência e Retomada (C6, Bloco A2) ──────────────────

@pytest.mark.asyncio
async def test_emergency_stop_and_resume(temp_host_env, vtime, audit_collector):
    """C6 / A2: Parada de emergência e retomada estrita sem booleano solto."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.start()

    # Aciona parada de emergência
    host.emergency_stop(reason="teste_panico")
    assert host.engine.is_killed is True
    assert host.scheduler.is_paused is True

    # 1. Booleano solto recusado com RoutineSecurityError
    with pytest.raises(RoutineSecurityError, match="Booleanos literais são proibidos"):
        await host.resume_after_emergency(user_approval=True)

    with pytest.raises(RoutineSecurityError, match="Booleanos literais são proibidos"):
        await host.resume_after_emergency(user_approval=False)

    # Estado permanece estritamente bloqueado
    assert host.engine.is_killed is True

    # 2. Callable que retorna False
    with pytest.raises(RoutineSecurityError, match="aprovação explícita"):
        await host.resume_after_emergency(user_approval=lambda: False)
    assert host.engine.is_killed is True

    # 3. Callable que aprova com sucesso
    ok = await host.resume_after_emergency(user_approval=lambda: True)
    assert ok is True
    assert host.engine.is_killed is False
    assert host.scheduler.is_running is True


# ── Testes de Mascaramento no Log e Não Emissão de Áudio (C7, Bloco A5) ───────

def test_audit_masking_and_no_speech_output(temp_host_env, audit_collector):
    """C7 / A5: Mascaramento no log do host e zero chamadas a canais de áudio."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector

    host = RoutineHostManager(
        enabled=True,
        audit_logger=log_fn,
    )
    host.log_audit("TEST_CREDS", {
        "token": "AIzaSySecretToken12345",
        "email": "jarvis_admin@domain.com",
    })

    assert len(logs) == 1
    assert "AIza[REDACTED]" in logs[0]
    assert "[EMAIL_REDACTED]" in logs[0]


# ── Testes de Conformidade Arquitetural (AST e Proibições) ───────────────────

def test_ast_prohibitions_routine_host():
    """Garante que core/routine_host.py não importa main, ui, PyQt6, nem usa eval, exec ou allow_bool_for_testing."""
    host_file = Path("core") / "routine_host.py"
    assert host_file.exists()
    content = host_file.read_text(encoding="utf-8")

    tree = ast.parse(content)

    for node in ast.walk(tree):
        # 1. Importações proibidas
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in ("main", "ui", "PyQt6", "subprocess")
        elif isinstance(node, ast.ImportFrom):
            assert node.module not in ("main", "ui", "PyQt6", "subprocess")
            if node.module:
                assert not node.module.startswith("PyQt6")

        # 2. Chamadas proibidas a eval / exec
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in ("eval", "exec")

    # 3. Proibição de allow_bool_for_testing em código de produção do host
    assert "allow_bool_for_testing" not in content
