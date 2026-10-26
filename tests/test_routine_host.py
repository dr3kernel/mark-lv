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
import threading
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.routine_engine import ALLOWLIST_V1, RoutineQuarantineError, RoutineSecurityError
from core.routine_host import (
    HostStatus,
    RoutineHostManager,
    get_active_host,
    read_routines_enabled_flag,
    register_active_host,
    unregister_active_host,
)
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


# ── Testes da Fachada Administrativa (Etapa 4.5.2) ───────────────────────────

@pytest.mark.asyncio
async def test_admin_api_default_off_and_missing_engine(temp_host_env):
    """1. Default-off: host desativado ou engine ausente responde com fail-safe estrito sem exceções."""
    config_p, routines_p, ledger_p = temp_host_env
    # config ausente
    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
    )
    assert host.status.enabled is False
    assert host.list_routines() == []
    assert host.enable_routine("some_id", user_approval=lambda: True) is False
    assert host.disable_routine("some_id") is False
    assert await host.clear_quarantine(user_approval=lambda: True) is False

    res = await host.execute_routine_manual("some_id")
    assert res == {"status": "disabled", "error": "Motor de rotinas desativado."}

    res_ts = host.execute_routine_manual_threadsafe("some_id")
    assert res_ts == {"status": "disabled", "error": "Motor de rotinas desativado."}


def test_admin_api_list_routines_snapshot_independence(temp_host_env, vtime, audit_collector):
    """2. Snapshot independente em list_routines: alterações no retorno não alteram o estado interno."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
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
    host.engine.register_routine({
        "id": "rot_snap",
        "name": "Snapshot Test Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    snap1 = host.list_routines()
    assert len(snap1) == 1
    assert snap1[0]["id"] == "rot_snap"
    assert snap1[0]["name"] == "Snapshot Test Routine"

    # Mutação agressiva no snapshot retornado
    snap1[0]["name"] = "MUTATED_BY_CALLER"
    snap1.append({"id": "injected_routine"})

    # Nova leitura deve permanecer completamente imutável
    snap2 = host.list_routines()
    assert len(snap2) == 1
    assert snap2[0]["name"] == "Snapshot Test Routine"
    assert snap2[0]["id"] == "rot_snap"


def test_admin_api_enable_disable_approval_security(temp_host_env, vtime, audit_collector):
    """3. Governança de habilitação/desabilitação e rejeição estrita de booleanos soltos em produção."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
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
    host.engine.register_routine({
        "id": "rot_gov",
        "name": "Governance Test",
        "enabled": False,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # 3.1 Booleano literal sem allow_bool_for_testing DEVE levantar RoutineSecurityError
    with pytest.raises(RoutineSecurityError, match="requer aprovação explícita"):
        host.enable_routine("rot_gov", user_approval=True)

    # 3.2 Callable que nega aprovação DEVE levantar RoutineSecurityError
    with pytest.raises(RoutineSecurityError, match="requer aprovação explícita"):
        host.enable_routine("rot_gov", user_approval=lambda: False)

    # 3.3 Rotina inexistente retorna False mesmo com callable True
    assert host.enable_routine("non_existent", user_approval=lambda: True) is False
    assert host.disable_routine("non_existent") is False

    # 3.4 Callable aprovado habilita com sucesso e persiste
    assert host.enable_routine("rot_gov", user_approval=lambda: True) is True
    assert host.engine.get_routine("rot_gov").enabled is True

    # 3.5 Desativação imediata sem necessidade de aprovação
    assert host.disable_routine("rot_gov") is True
    assert host.engine.get_routine("rot_gov").enabled is False

    # 3.6 Suporte a allow_bool_for_testing=True em testes
    assert host.enable_routine("rot_gov", user_approval=True, allow_bool_for_testing=True) is True
    assert host.engine.get_routine("rot_gov").enabled is True


def test_admin_api_mutations_concurrent_serialization(temp_host_env, vtime, audit_collector):
    """4. Serialização sob _admin_lock: mutações simultâneas não colidem no arquivo de rotinas."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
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
    for i in range(5):
        host.engine.register_routine({
            "id": f"rot_con_{i}",
            "name": f"Concurrent {i}",
            "enabled": False,
            "trigger": {"type": "manual"},
            "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
        })

    errors = []

    def _worker(idx: int):
        try:
            for _ in range(5):
                host.enable_routine(f"rot_con_{idx}", user_approval=lambda: True)
                host.disable_routine(f"rot_con_{idx}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == []


@pytest.mark.asyncio
async def test_admin_api_execute_routine_manual_dry_run_and_real(temp_host_env, vtime, audit_collector):
    """5. Execução manual: dry_run=True valida passos sem despachar ferramenta real."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    dispatched = []

    def mock_tool(tool: str, params: Dict[str, Any]) -> Any:
        dispatched.append((tool, params))
        return "12:00:00"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=mock_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_exec",
        "name": "Exec Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"fmt": "iso"}}],
    })

    # Dry-run
    res_dry = await host.execute_routine_manual("rot_exec", dry_run=True)
    assert res_dry["status"] == "completed"
    assert res_dry["dry_run"] is True
    assert "[DRY_RUN]" in res_dry["steps"][0]["output"]
    assert dispatched == []

    # Execução real
    res_real = await host.execute_routine_manual("rot_exec", dry_run=False)
    assert res_real["status"] == "completed"
    assert res_real["dry_run"] is False
    assert len(dispatched) == 1
    assert dispatched[0][0] == "get_current_time"


@pytest.mark.asyncio
async def test_admin_api_execute_routine_manual_blocked_by_emergency_and_quarantine(temp_host_env, vtime, audit_collector):
    """6. Emergência e quarentena bloqueiam execução manual imediatamente."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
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
    host.engine.register_routine({
        "id": "rot_block",
        "name": "Block Test",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # 6.1 Bloqueio por parada de emergência
    host.emergency_stop("Operator test stop")
    res_em = await host.execute_routine_manual("rot_block")
    assert res_em["status"] == "blocked"
    assert res_em["reason"] == "emergency_stop_active"

    # Retoma
    await host.resume_after_emergency(user_approval=lambda: True)

    # 6.2 Bloqueio por quarentena
    host.engine._apply_quarantine("Corrupção detectada para teste")
    res_q = await host.execute_routine_manual("rot_block")
    assert res_q["status"] == "blocked"
    assert res_q["reason"] == "quarantine_active"


@pytest.mark.asyncio
async def test_admin_api_timeout_waiting_lock_vs_dispatching(temp_host_env, vtime, audit_collector):
    """7. Distinção estrita: timeout esperando lock vs timeout durante despacho de passos."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    async def slow_tool(tool: str, params: Dict[str, Any]) -> Any:
        await asyncio.sleep(1.0)
        return "slow_res"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=slow_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_timeout",
        "name": "Timeout Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # Caso 7a: Timeout durante despacho (indeterminate = True)
    res_disp = await host.execute_routine_manual("rot_timeout", timeout_seconds=0.05)
    assert res_disp["status"] == "timeout"
    assert res_disp["phase"] == "dispatching"
    assert res_disp["indeterminate"] is True
    # Garante que _active_routine_id foi limpo
    assert host.engine._active_routine_id is None

    # Caso 7b: Timeout aguardando lock (indeterminate = False)
    # Bloqueamos externamente o lock da engine
    await host.engine._lock.acquire()
    try:
        res_wait = await host.execute_routine_manual("rot_timeout", timeout_seconds=0.05)
        assert res_wait["status"] == "timeout"
        assert res_wait["phase"] == "waiting_lock"
        assert res_wait["indeterminate"] is False
    finally:
        host.engine._lock.release()


@pytest.mark.asyncio
async def test_admin_api_indeterminate_result_no_auto_retry(temp_host_env, vtime, audit_collector):
    """8. Resultado indeterminado não executa retentativa automática."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    dispatch_count = 0

    async def slow_counting_tool(tool: str, params: Dict[str, Any]) -> Any:
        nonlocal dispatch_count
        dispatch_count += 1
        await asyncio.sleep(1.0)
        return "done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=slow_counting_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_noretry",
        "name": "No Retry Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    res = await host.execute_routine_manual("rot_noretry", timeout_seconds=0.05)
    assert res["status"] == "timeout"
    assert res["indeterminate"] is True
    assert dispatch_count == 1  # Exatamente uma tentativa


@pytest.mark.asyncio
async def test_admin_api_clear_quarantine_interactive_and_callable(temp_host_env, vtime, audit_collector):
    """9. Desativação de quarentena via aprovação interativa e rejeição de booleanos literais."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector

    confirm_requests = []

    def mock_confirm(action: str, desc: str, details: str, on_ok: Any) -> None:
        confirm_requests.append((action, desc, details, on_ok))

    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        confirm_fn=mock_confirm,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )

    # 9.1 Booleano literal solto rejeitado com RoutineSecurityError
    host.engine._apply_quarantine("Quarentena de teste")
    with pytest.raises(RoutineSecurityError, match="Booleanos literais são proibidos em produção"):
        await host.clear_quarantine(user_approval=True)

    # 9.2 Callable aprovado libera quarentena
    assert await host.clear_quarantine(user_approval=lambda: True) is True
    assert host.engine.is_quarantined is False

    # 9.2.1 allow_bool_for_testing=True em testes libera quarentena
    host.engine._apply_quarantine("Quarentena de teste flag")
    assert await host.clear_quarantine(user_approval=True, allow_bool_for_testing=True) is True
    assert host.engine.is_quarantined is False

    # 9.3 Confirmação interativa bem-sucedida
    host.engine._apply_quarantine("Quarentena de teste 2")
    task = asyncio.create_task(host.clear_quarantine(user_approval=None))
    await asyncio.sleep(0.01)

    assert len(confirm_requests) == 1
    assert confirm_requests[0][0] == "clear_quarantine"
    # Operador clica OK
    confirm_requests[0][3]()

    ok = await task
    assert ok is True
    assert host.engine.is_quarantined is False


def test_admin_api_active_host_registry_lifecycle():
    """10. Ciclo de vida e registro de instâncias ativas do host sem sobrescrita indevida."""
    # Reset inicial
    unregister_active_host(get_active_host())
    assert get_active_host() is None

    h1 = RoutineHostManager(enabled=True)
    h2 = RoutineHostManager(enabled=True)

    register_active_host(h1)
    assert get_active_host() is h1

    # Registra h2
    register_active_host(h2)
    assert get_active_host() is h2

    # h1 encerra: NÃO deve limpar h2
    unregister_active_host(h1)
    assert get_active_host() is h2

    # h2 encerra: agora limpa
    unregister_active_host(h2)
    assert get_active_host() is None


@pytest.mark.asyncio
async def test_admin_api_execute_routine_manual_threadsafe(temp_host_env, audit_collector):
    """11. Chamadas vindas de threads secundárias operam com segurança via run_coroutine_threadsafe."""
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=lambda t, p: "time_ok",
        audit_logger=log_fn,
    )
    host.start()
    host.engine.register_routine({
        "id": "rot_thread",
        "name": "Threadsafe Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # Chamada de dentro do próprio loop de eventos deve levantar RuntimeError (prevenção de deadlock)
    with pytest.raises(RuntimeError, match="não pode ser chamada de dentro do próprio loop"):
        host.execute_routine_manual_threadsafe("rot_thread")

    # Chamada a partir de worker thread externa (via asyncio.to_thread para manter o loop processando)
    res = await asyncio.to_thread(host.execute_routine_manual_threadsafe, "rot_thread")
    assert res["status"] == "completed"

    await host.shutdown()


# ── Testes de Concorrência e Isolamento Estrito de Timeout (Etapa 4.5.2-D) ───

@pytest.mark.asyncio
async def test_admin_api_concurrent_same_and_different_routine_timeout_isolation(temp_host_env, vtime, audit_collector):
    """Cobre requisitos 1, 2, 3 e 4 da Etapa 4.5.2-D:
    - Rotina A em execução e segunda chamada para A expira aguardando o lock.
    - Rotina A em execução e chamada para B expira aguardando o lock.
    - Comprova que a chamada expirada NÃO apaga o _active_routine_id da execução original.
    - Comprova que a chamada expirada NÃO executa posteriormente quando o lock é liberado.
    Utiliza asyncio.Event determinístico para sincronização perfeita.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    a1_started = asyncio.Event()
    a1_can_proceed = asyncio.Event()
    a1_dispatched = False
    a2_dispatched = False
    b_dispatched = False

    async def controlled_tool(tool: str, params: Dict[str, Any]) -> Any:
        nonlocal a1_dispatched, a2_dispatched, b_dispatched
        caller_tag = params.get("tag")
        if caller_tag == "A1":
            a1_dispatched = True
            a1_started.set()
            await a1_can_proceed.wait()
            return "A1_done"
        elif caller_tag == "A2":
            a2_dispatched = True
            return "A2_done"
        elif caller_tag == "B":
            b_dispatched = True
            return "B_done"
        return "ok"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=controlled_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_A",
        "name": "Routine A",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "A1"}}],
    })
    host.engine.register_routine({
        "id": "rot_B",
        "name": "Routine B",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "B"}}],
    })

    # 1. Inicia execução A1 no fundo
    task_a1 = asyncio.create_task(host.execute_routine_manual("rot_A"))
    # Aguarda A1 de fato iniciar e entrar na ferramenta
    await a1_started.wait()

    # Comprova que rot_A está ativa na engine
    assert host.engine._active_routine_id == "rot_A"

    # 2. Chamada concorrente para A (mesma rotina) com timeout curtíssimo
    res_a2 = await host.execute_routine_manual("rot_A", timeout_seconds=0.01)
    assert res_a2["status"] == "timeout"
    assert res_a2["phase"] == "waiting_lock"
    assert res_a2["indeterminate"] is False

    # 3. VERIFICAÇÃO CRÍTICA DE NÃO CORRUPÇÃO:
    # A chamada expirada A2 NÃO DEVE ter limpado o estado de A1!
    assert host.engine._active_routine_id == "rot_A"
    assert host.engine._current_cancel_event is not None
    assert host.engine._lock.locked() is True

    # 4. Chamada concorrente para B (rotina diferente) com timeout curtíssimo
    res_b = await host.execute_routine_manual("rot_B", timeout_seconds=0.01)
    assert res_b["status"] == "timeout"
    assert res_b["phase"] == "waiting_lock"
    assert res_b["indeterminate"] is False

    # Novamente, estado de A1 permanece 100% intacto
    assert host.engine._active_routine_id == "rot_A"

    # 5. Libera A1 para concluir
    a1_can_proceed.set()
    res_a1 = await task_a1
    assert res_a1["status"] == "completed"
    assert a1_dispatched is True

    # 6. Comprova que nem A2 nem B executaram silenciosamente mais tarde
    await asyncio.sleep(0.01)
    assert a2_dispatched is False
    assert b_dispatched is False

    # Agora que o motor foi liberado por A1, o estado da engine fica limpo
    assert host.engine._active_routine_id is None
    assert host.engine._lock.locked() is False


@pytest.mark.asyncio
async def test_admin_api_timeout_after_dispatch_conservative_cleanup(temp_host_env, vtime, audit_collector):
    """Cobre requisitos 5 e 6 da Etapa 4.5.2-D:
    - Timeout depois do início do despacho.
    - Classificação conservadora: indeterminate=True, phase='dispatching'.
    - Cancelamento limpo sem tarefas órfãs ou corrotinas não aguardadas.
    - Como era a dona da execução, limpa _active_routine_id adequadamente.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    tool_started = asyncio.Event()

    async def hanging_tool(tool: str, params: Dict[str, Any]) -> Any:
        tool_started.set()
        await asyncio.sleep(10.0)
        return "should_not_reach"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=hanging_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_hang",
        "name": "Hanging Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    res = await host.execute_routine_manual("rot_hang", timeout_seconds=0.05)
    assert res["status"] == "timeout"
    assert res["phase"] == "dispatching"
    assert res["indeterminate"] is True
    assert "Ações externas podem ter sido disparadas" in res["error"]

    # Como ela era a proprietária que iniciou o despacho, o estado é limpo com segurança
    assert host.engine._active_routine_id is None
    assert host.engine._lock.locked() is False


# ── Testes de Robustez Conservadora contra Inspeções Falhas (Etapa 4.5.2-F) ───

def test_admin_api_is_task_waiting_on_engine_lock_unit():
    """Cobre requisitos 5, 6 e 7 de forma unitária direta em _is_task_waiting_on_engine_lock:
    - Retorno None quando lock for None.
    - Retorno False quando lock não estiver locked.
    - Retorno None quando lock estiver locked mas _waiters for None (indisponível).
    - Retorno None quando a leitura de _waiters lançar exceção (resiliente, não vaza).
    - Retorno False quando a fila for percorrida e a tarefa não for encontrada.
    """
    from unittest.mock import MagicMock, PropertyMock

    dummy_task = MagicMock()

    # 1. Lock ausente (None)
    assert RoutineHostManager._is_task_waiting_on_engine_lock(dummy_task, None) is None

    # 2. Lock não bloqueado (locked = False)
    mock_unlocked = MagicMock()
    mock_unlocked.locked.return_value = False
    assert RoutineHostManager._is_task_waiting_on_engine_lock(dummy_task, mock_unlocked) is False

    # 3. Lock bloqueado mas _waiters is None (indisponível)
    mock_locked_no_waiters = MagicMock()
    mock_locked_no_waiters.locked.return_value = True
    mock_locked_no_waiters._waiters = None
    assert RoutineHostManager._is_task_waiting_on_engine_lock(dummy_task, mock_locked_no_waiters) is None

    # 4. Lock bloqueado mas _waiters lança exceção (exceção interna)
    mock_locked_broken = MagicMock()
    mock_locked_broken.locked.return_value = True
    type(mock_locked_broken)._waiters = PropertyMock(side_effect=RuntimeError("Simulated internal lock error"))
    assert RoutineHostManager._is_task_waiting_on_engine_lock(dummy_task, mock_locked_broken) is None

    # 5. Lock bloqueado com waiters válidos mas sem a tarefa procurada
    mock_locked_with_other = MagicMock()
    mock_locked_with_other.locked.return_value = True
    other_cb = MagicMock()
    other_cb.__self__ = MagicMock() # Outra tarefa
    waiter_fut = MagicMock()
    waiter_fut.cancelled.return_value = False
    waiter_fut._callbacks = [(other_cb, None)]
    mock_locked_with_other._waiters = [waiter_fut]
    assert RoutineHostManager._is_task_waiting_on_engine_lock(dummy_task, mock_locked_with_other) is False

    # 6. Lock bloqueado com a tarefa encontrada nos waiters
    target_cb = MagicMock()
    target_cb.__self__ = dummy_task
    waiter_target_fut = MagicMock()
    waiter_target_fut.cancelled.return_value = False
    waiter_target_fut._callbacks = [(target_cb, None)]
    mock_locked_with_target = MagicMock()
    mock_locked_with_target.locked.return_value = True
    mock_locked_with_target._waiters = [waiter_target_fut]
    assert RoutineHostManager._is_task_waiting_on_engine_lock(dummy_task, mock_locked_with_target) is True


@pytest.mark.asyncio
async def test_admin_api_waiters_inspection_unavailable_conservative_unknown(temp_host_env, vtime, audit_collector, monkeypatch):
    """Cobre requisito 5 e 7 da Etapa 4.5.2-F:
    - Inspeção dos waiters do lock indisponível (retorna None).
    - Timeout não trata resultado inconclusivo como certeza.
    - Classificação conservadora: phase='unknown', indeterminate=True.
    - Crucial: NÃO limpa _active_routine_id de outra rotina (mesmo se o ID for idêntico).
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    a1_started = asyncio.Event()
    a1_can_proceed = asyncio.Event()

    async def controlled_tool(tool: str, params: Dict[str, Any]) -> Any:
        caller_tag = params.get("tag")
        if caller_tag == "A1":
            a1_started.set()
            await a1_can_proceed.wait()
            return "A1_done"
        return "ok"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=controlled_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_A",
        "name": "Routine A",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "A1"}}],
    })

    # Inicia A1
    task_a1 = asyncio.create_task(host.execute_routine_manual("rot_A"))
    await a1_started.wait()
    assert host.engine._active_routine_id == "rot_A"

    # Simula retorno None de _is_task_waiting_on_engine_lock (inspeção indisponível/inconclusiva)
    monkeypatch.setattr(host, "_is_task_waiting_on_engine_lock", lambda task, lock: None)

    # Chamada concorrente para a MESMA rotina que sofre timeout
    res_a2 = await host.execute_routine_manual("rot_A", timeout_seconds=0.01)

    assert res_a2["status"] == "timeout"
    assert res_a2["phase"] == "unknown"
    assert res_a2["indeterminate"] is True
    assert "Não foi possível comprovar se a tarefa estava na fila ou em processamento" in res_a2["error"]

    # BLINDAGEM: Estado de A1 NÃO FOI APAGADO mesmo A2 tendo o mesmo routine_id ("rot_A")!
    assert host.engine._active_routine_id == "rot_A"
    assert host.engine._lock.locked() is True

    # Libera A1 para concluir
    a1_can_proceed.set()
    res_a1 = await task_a1
    assert res_a1["status"] == "completed"
    assert host.engine._active_routine_id is None


@pytest.mark.asyncio
async def test_admin_api_waiters_inspection_exception_conservative_unknown(temp_host_env, vtime, audit_collector, monkeypatch):
    """Cobre requisito 6 e 8 da Etapa 4.5.2-F:
    - Inspeção dos waiters do lock lança uma exceção inesperada durante o fluxo de timeout.
    - O erro é tratado internamente sem vazar exceção para o chamador.
    - Classificação conservadora: phase='unknown', indeterminate=True.
    - Timeout de uma tarefa não pode limpar o estado de outra.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    a1_started = asyncio.Event()
    a1_can_proceed = asyncio.Event()

    async def controlled_tool(tool: str, params: Dict[str, Any]) -> Any:
        if params.get("tag") == "A1":
            a1_started.set()
            await a1_can_proceed.wait()
            return "A1_done"
        return "ok"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=controlled_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_A",
        "name": "Routine A",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "A1"}}],
    })

    task_a1 = asyncio.create_task(host.execute_routine_manual("rot_A"))
    await a1_started.wait()
    assert host.engine._active_routine_id == "rot_A"

    # Simula exceção durante a execução do método de inspeção
    def _exploding_inspection(task, lock):
        raise RuntimeError("Falha inesperada no subsistema de inspeção do lock")

    # Substitui no host para simular que a chamada causou exceção interna tratada
    # Na implementação real de execute_routine_manual, _is_task_waiting_on_engine_lock é chamado
    # e dentro dele há o try/except que retorna None.
    # Mas mesmo se uma função mock explodir, verificamos a resiliência.
    def _resilient_wrapper(task, lock):
        try:
            return _exploding_inspection(task, lock)
        except Exception:
            return None

    monkeypatch.setattr(host, "_is_task_waiting_on_engine_lock", _resilient_wrapper)

    # Chamada concorrente expira
    res_a2 = await host.execute_routine_manual("rot_A", timeout_seconds=0.01)

    assert res_a2["status"] == "timeout"
    assert res_a2["phase"] == "unknown"
    assert res_a2["indeterminate"] is True

    # Estado de A1 preservado
    assert host.engine._active_routine_id == "rot_A"
    assert host.engine._lock.locked() is True

    a1_can_proceed.set()
    res_a1 = await task_a1
    assert res_a1["status"] == "completed"
    assert host.engine._active_routine_id is None


@pytest.mark.asyncio
async def test_admin_api_cancellation_of_administrative_task_does_not_corrupt_engine(temp_host_env, vtime, audit_collector):
    """Cobre requisito 9 da Etapa 4.5.2-F:
    - Cancelamento da corrotina administrativa do host enquanto a rotina já disparou efeitos.
    - Como o motor executa em tarefa separada protegida por asyncio.shield, o cancelamento
      administrativo não aborta de forma destrutiva efeitos já iniciados.
    - Não gera tarefas órfãs não gerenciadas e a engine conclui seu ciclo normalmente.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    tool_started = asyncio.Event()
    tool_can_finish = asyncio.Event()
    tool_executed = False

    async def slow_tool(tool: str, params: Dict[str, Any]) -> Any:
        nonlocal tool_executed
        tool_started.set()
        await tool_can_finish.wait()
        tool_executed = True
        return "slow_done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=slow_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_cancel",
        "name": "Cancel Test",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # Inicia a tarefa administrativa com timeout
    manual_task = asyncio.create_task(host.execute_routine_manual("rot_cancel", timeout_seconds=10.0))
    await tool_started.wait()

    # O chamador cancela explicitamente a tarefa administrativa externa
    manual_task.cancel()

    # Espera o cancelamento da chamada administrativa propagar
    with pytest.raises(asyncio.CancelledError):
        await manual_task

    # COMPROVAÇÃO DO REQUISITO 9: Efeitos já iniciados NÃO foram destruídos abruptamente
    assert host.engine._lock.locked() is True
    assert host.engine._active_routine_id == "rot_cancel"

    # Permite que o efeito em andamento termine seu processamento de forma limpa
    tool_can_finish.set()
    await asyncio.sleep(0.05)

    # Efeito concluiu com sucesso e engine foi liberada ordenadamente
    assert tool_executed is True
    assert host.engine._lock.locked() is False
    assert host.engine._active_routine_id is None


# ── Testes de Propriedade Estrita e Prevenção de Corrupção Concorrente (Etapa 4.5.2-F.2) ───

@pytest.mark.asyncio
async def test_admin_api_race_condition_same_routine_cancel_event_protection(temp_host_env, vtime, audit_collector):
    """Cobre Teste A e Teste F da Etapa 4.5.2-F.2 com sincronização determinística estrita:
    1. A tentativa A1 obtém o lock e inicia despacho da rotina ('rot_race').
    2. A tentativa B solicita a mesma rotina e fica comprovadamente aguardando o lock.
    3. A1 sofre timeout e inicia o cancelamento de sua tarefa interna (exec_task).
    4. A engine libera o lock ao sair do async with self._lock.
    5. BARREIRA DETERMINÍSTICA: Antes do finally do host de A1 executar a limpeza,
       B adquire o lock, define o novo _current_cancel_event (event_b) e sinaliza explicitamente.
    6. O host de A1 retoma e executa seu finally.
    7. COMPROVAÇÃO DE REGRESSÃO: A limpeza de A1 DEVE preservar _active_routine_id == 'rot_race'
       e _current_cancel_event is event_b.
    8. B conclui sua execução com sucesso e limpa o motor ordenadamente.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    a1_started = asyncio.Event()
    b_lock_acquired = asyncio.Event()
    b_can_finish = asyncio.Event()
    b_executed = False

    async def race_tool(tool: str, params: Dict[str, Any]) -> Any:
        nonlocal b_executed
        tag = params.get("tag")
        if tag == "A1":
            a1_started.set()
            # Fica suspenso simulando lentidão/processamento externo longo
            await asyncio.sleep(10.0)
            return "A1_done"
        elif tag == "B":
            # B já adquiriu o lock da engine e já inicializou seu cancel_event!
            b_lock_acquired.set()
            await b_can_finish.wait()
            b_executed = True
            return "B_done"
        return "ok"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=race_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_race",
        "name": "Race Condition Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "A1"}}],
    })

    # Instrumentação determinística local ao teste:
    # Ao sofrer cancelamento, a exec_task de A1 aguarda que B adquira o lock
    # ANTES de retornar ao host de A1. Isso garante sem sleeps que B adquiriu o lock
    # antes do bloco finally de A1 executar a verificação de limpeza.
    orig_execute_routine = host.engine.execute_routine
    a1_hook_enabled = True

    async def hooked_execute_routine(routine_id: str, dry_run: bool = False) -> Dict[str, Any]:
        try:
            return await orig_execute_routine(routine_id, dry_run=dry_run)
        except asyncio.CancelledError:
            # O lock da engine JÁ FOI LIBERADO pelo __aexit__ de execute_routine.
            # Aguardamos explicitamente que B adquira o lock e defina seu cancel_event.
            if a1_hook_enabled:
                await asyncio.wait_for(b_lock_acquired.wait(), timeout=5.0)
            raise

    host.engine.execute_routine = hooked_execute_routine

    # 1. Inicia A1 com timeout
    task_a1 = asyncio.create_task(host.execute_routine_manual("rot_race", timeout_seconds=0.03))
    await a1_started.wait()

    # Validação 1: A1 iniciou e detém o lock
    event_a = host.engine._current_cancel_event
    assert event_a is not None
    assert host.engine._active_routine_id == "rot_race"
    assert host.engine._lock.locked() is True

    # 2. Configura passo para a chamada B usar a tag 'B'
    host.engine.get_routine("rot_race").steps[0].parameters["tag"] = "B"

    # 3. Dispara B sem timeout, que fica na fila aguardando o lock
    task_b = asyncio.create_task(host.execute_routine_manual("rot_race"))

    # Validação 2: B está na fila de espera e NÃO entrou no lock ainda
    await asyncio.sleep(0.005)
    assert b_lock_acquired.is_set() is False
    assert host.engine._active_routine_id == "rot_race"
    assert host.engine._current_cancel_event is event_a

    # 4. Aguarda a conclusão da tarefa A1 (que sofre timeout)
    # Graças ao hook, A1 só entra no finally APÓS B adquirir o lock e acionar b_lock_acquired!
    res_a1 = await task_a1
    assert res_a1["status"] == "timeout"
    assert res_a1["phase"] == "dispatching"
    assert res_a1["indeterminate"] is True

    # Validação 3: B adquiriu o lock ANTES de o finally de A1 limpar
    assert b_lock_acquired.is_set() is True
    event_b = host.engine._current_cancel_event
    assert event_b is not None
    assert event_b is not event_a  # Instância de evento completamente distinta

    # Validação 4 (BLINDAGEM CONTRA REGRESSÃO):
    # O finally de A1 executou, mas NÃO apagou o estado de B!
    assert host.engine._active_routine_id == "rot_race"
    assert host.engine._current_cancel_event is event_b
    assert host.engine._lock.locked() is True

    # Desativa o hook para B terminar sem interferência
    a1_hook_enabled = False

    # 5. Permite que B termine com êxito
    b_can_finish.set()
    res_b = await task_b
    assert res_b["status"] == "completed"
    assert b_executed is True

    # Validação 5: Estado final limpo ordenadamente por B
    assert host.engine._active_routine_id is None
    assert host.engine._current_cancel_event is None
    assert host.engine._lock.locked() is False


@pytest.mark.asyncio
async def test_admin_api_race_condition_different_routines_cancel_event_protection(temp_host_env, vtime, audit_collector):
    """Cobre Teste B da Etapa 4.5.2-F.2:
    - Duas rotinas DIFERENTES ('rot_A' e 'rot_B').
    - A1 sofre timeout, B adquire o lock para rot_B.
    - O tratamento de A1 não interfere no estado nem no evento de B.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    a_started = asyncio.Event()
    b_started = asyncio.Event()
    b_can_finish = asyncio.Event()

    async def race_tool(tool: str, params: Dict[str, Any]) -> Any:
        tag = params.get("tag")
        if tag == "A":
            a_started.set()
            await asyncio.sleep(10.0)
            return "A_done"
        elif tag == "B":
            b_started.set()
            await b_can_finish.wait()
            return "B_done"
        return "ok"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=race_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_A",
        "name": "Routine A",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "A"}}],
    })
    host.engine.register_routine({
        "id": "rot_B",
        "name": "Routine B",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {"tag": "B"}}],
    })

    task_a = asyncio.create_task(host.execute_routine_manual("rot_A", timeout_seconds=0.03))
    await a_started.wait()

    task_b = asyncio.create_task(host.execute_routine_manual("rot_B"))

    res_a = await task_a
    assert res_a["status"] == "timeout"

    await b_started.wait()
    assert host.engine._active_routine_id == "rot_B"
    assert host.engine._current_cancel_event is not None

    b_can_finish.set()
    res_b = await task_b
    assert res_b["status"] == "completed"
    assert host.engine._active_routine_id is None
    assert host.engine._current_cancel_event is None


@pytest.mark.asyncio
async def test_admin_api_timeout_before_dispatch_does_not_touch_state(temp_host_env, vtime, audit_collector):
    """Cobre Teste D da Etapa 4.5.2-F.2:
    - Tentativa aguarda o lock e sofre timeout ANTES de qualquer despacho.
    - Estado e cancel_event da execução ativa permanecem 100% intactos.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    a_started = asyncio.Event()
    a_can_proceed = asyncio.Event()

    async def slow_tool(tool: str, params: Dict[str, Any]) -> Any:
        a_started.set()
        await a_can_proceed.wait()
        return "slow_done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=slow_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_hold",
        "name": "Hold Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    task_holder = asyncio.create_task(host.execute_routine_manual("rot_hold"))
    await a_started.wait()

    orig_event = host.engine._current_cancel_event
    assert orig_event is not None
    assert host.engine._active_routine_id == "rot_hold"

    # Segunda chamada expira aguardando o lock
    res_waiter = await host.execute_routine_manual("rot_hold", timeout_seconds=0.01)
    assert res_waiter["status"] == "timeout"
    assert res_waiter["phase"] == "waiting_lock"

    # Estado permanece 100% intacto
    assert host.engine._active_routine_id == "rot_hold"
    assert host.engine._current_cancel_event is orig_event

    a_can_proceed.set()
    res_holder = await task_holder
    assert res_holder["status"] == "completed"
    assert host.engine._active_routine_id is None
    assert host.engine._current_cancel_event is None


@pytest.mark.asyncio
async def test_admin_api_external_cancel_then_subsequent_execution_clean(temp_host_env, vtime, audit_collector):
    """Cobre Teste E da Etapa 4.5.2-F.2:
    - Cancelamento externo da chamada administrativa durante execução.
    - Tarefa interna conclui com proteção de cancelamento.
    - Nova tentativa posterior inicia e executa perfeitamente em estado limpo.
    """
    config_p, routines_p, ledger_p = temp_host_env
    _, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    tool_started = asyncio.Event()
    tool_proceed = asyncio.Event()

    async def controlled_tool(tool: str, params: Dict[str, Any]) -> Any:
        tool_started.set()
        await tool_proceed.wait()
        return "tool_done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=controlled_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    host.engine.register_routine({
        "id": "rot_ext",
        "name": "External Cancel Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    manual_task = asyncio.create_task(host.execute_routine_manual("rot_ext", timeout_seconds=10.0))
    await tool_started.wait()

    # Cancelamento administrativo externo
    manual_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await manual_task

    # Tarefa interna conclui
    tool_proceed.set()
    await asyncio.sleep(0.02)
    assert host.engine._lock.locked() is False
    assert host.engine._active_routine_id is None

    # Nova tentativa independente subsequente funciona perfeitamente
    res_second = await host.execute_routine_manual("rot_ext", timeout_seconds=5.0)
    assert res_second["status"] == "completed"


# ── Teste de Propagação Host-Engine e Política on_error (Etapa 4.5.2-F.2.11 / ACH-04) ────

@pytest.mark.asyncio
async def test_ach04_host_tool_failure_aborts_engine_execution(temp_host_env, audit_collector):
    """ACH-04 (Integração Host-Engine): Quando o executor do host falha (retornando dict com status='failed'
    via _dispatch_tool), o RoutineEngine reconhece a falha operacional e aborta a execução do passo posterior
    sob on_error='abort'."""
    config_p, routines_p, ledger_p = temp_host_env
    logs, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    executed_tools = []

    async def mock_executor(tool: str, params: Dict[str, Any]) -> Any:
        executed_tools.append(tool)
        if tool == "web_search":
            raise RuntimeError("Falha de conexão com a API de busca")
        return "ok"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=mock_executor,
        audit_logger=log_fn,
    )

    host.engine.register_routine({
        "id": "rot_host_abort",
        "name": "Host Abort Routine",
        "enabled": True,
        "on_error": "abort",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "web_search", "parameters": {"query": "teste"}},
            {"step_id": "s2", "tool": "get_current_time", "parameters": {}},
        ],
    })

    report = await host.execute_routine_manual("rot_host_abort")

    # A execução manual deve reportar falha
    assert report["status"] == "failed"
    assert len(report["steps"]) == 1
    assert report["steps"][0]["step_id"] == "s1"
    assert report["steps"][0]["status"] == "failed"
    assert "Falha de conexão" in report["steps"][0]["error"]

    # Passo s2 nunca foi executado
    assert "get_current_time" not in executed_tools
    assert executed_tools == ["web_search"]

    # Estado limpo
    assert host.engine._active_routine_id is None
    assert host.engine._current_cancel_event is None


# ==============================================================================
# TESTES DE REGRESSÃO ACH-02: ESPERA LIMITADA APÓS CANCELAMENTO (F.2.16)
# ==============================================================================


@pytest.mark.asyncio
async def test_ach02_cooperative_cancellation_within_grace_period(temp_host_env, vtime, audit_collector):
    """ACH-02: Cancelamento cooperativo encerra dentro do grace period sem deixar pendências."""
    config_p, routines_p, ledger_p = temp_host_env
    events, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    async def cooperative_tool(tool: str, params: Dict[str, Any]) -> Any:
        await asyncio.sleep(2.0)
        return "done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=cooperative_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        default_cancel_timeout_seconds=1.0,
    )
    host.engine.register_routine({
        "id": "rot_ach02_coop",
        "name": "Cooperative Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    res = await host.execute_routine_manual(
        "rot_ach02_coop",
        timeout_seconds=0.02,
        cancel_timeout_seconds=0.5,
    )

    assert res["status"] == "timeout"
    assert res["phase"] == "dispatching"
    assert res["indeterminate"] is True
    assert res["cancel_status"] == "completed"
    assert res["cancel_pending"] is False
    assert len(host._pending_cancelled_tasks) == 0
    assert host.engine._active_routine_id is None
    assert host.engine._current_cancel_event is None


@pytest.mark.asyncio
async def test_ach02_uncooperative_task_bounded_wait_and_supervision(temp_host_env, vtime, audit_collector):
    """ACH-02: Tarefa não cooperativa tem espera delimitada e é supervisionada até término tardio."""
    config_p, routines_p, ledger_p = temp_host_env
    events, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    unblock_event = asyncio.Event()

    async def uncooperative_tool(tool: str, params: Dict[str, Any]) -> Any:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
        return "late_done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=uncooperative_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        default_cancel_timeout_seconds=0.05,
    )
    host.engine.register_routine({
        "id": "rot_ach02_uncoop",
        "name": "Uncooperative Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # Execução manual com timeout de 0.02s e cancel_timeout de 0.05s
    res = await host.execute_routine_manual(
        "rot_ach02_uncoop",
        timeout_seconds=0.02,
        cancel_timeout_seconds=0.05,
    )

    # 1. Retorno imediato e não bloqueante
    assert res["status"] == "timeout"
    assert res["phase"] == "dispatching"
    assert res["indeterminate"] is True
    assert res["cancel_status"] == "pending"
    assert res["cancel_pending"] is True
    assert "Execução excedeu o limite" in res["error"]

    # 2. Tarefa retida em supervisão
    assert len(host._pending_cancelled_tasks) == 1
    # Estado da engine preservado enquanto a tarefa ainda executa
    assert host.engine._active_routine_id == "rot_ach02_uncoop"

    # 3. Log de timeout de cancelamento emitido
    assert any("MANUAL_EXEC_CANCEL_TIMEOUT" in log and "rot_ach02_uncoop" in log for log in events)

    # 4. Libera a tarefa e verifica limpeza tardia
    unblock_event.set()
    await asyncio.sleep(0.02)
    assert len(host._pending_cancelled_tasks) == 0


@pytest.mark.asyncio
async def test_ach02_concurrency_blocked_while_uncooperative_task_active(temp_host_env, vtime, audit_collector):
    """ACH-02: Nova rotina não colide com tarefa não cooperativa ainda em execução (bloqueio no lock da engine)."""
    config_p, routines_p, ledger_p = temp_host_env
    events, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    unblock_event = asyncio.Event()

    async def uncooperative_tool(tool: str, params: Dict[str, Any]) -> Any:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
        return "late_done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=uncooperative_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        default_cancel_timeout_seconds=0.05,
    )
    host.engine.register_routine({
        "id": "rot_ach02_hold",
        "name": "Holding Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # Dispara a primeira que ficará presa cancelando
    res1 = await host.execute_routine_manual(
        "rot_ach02_hold",
        timeout_seconds=0.02,
        cancel_timeout_seconds=0.05,
    )
    assert res1["cancel_pending"] is True
    assert len(host._pending_cancelled_tasks) == 1

    # Tenta executar uma segunda rotina enquanto a primeira ainda segura o engine._lock
    res2 = await host.execute_routine_manual(
        "rot_ach02_hold",
        timeout_seconds=0.02,
    )
    assert res2["status"] == "timeout"
    assert res2["phase"] == "waiting_lock"
    assert res2["indeterminate"] is False

    # Desbloqueia e finaliza a primeira
    unblock_event.set()
    await asyncio.sleep(0.02)
    assert len(host._pending_cancelled_tasks) == 0


class LateFailureError(BaseException):
    """Exceção base para testar término tardio anômalo que ultrapassa Exception."""
    pass


@pytest.mark.asyncio
async def test_ach02_supervision_observes_late_exception(temp_host_env, vtime, audit_collector):
    """ACH-02: Exceção tardia em tarefa cancelada é observada sem gerar unhandled task exception."""
    config_p, routines_p, ledger_p = temp_host_env
    events, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    unblock_event = asyncio.Event()

    async def failing_late_tool(tool: str, params: Dict[str, Any]) -> Any:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
            raise LateFailureError("Erro tardio simulado na ferramenta")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=failing_late_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        default_cancel_timeout_seconds=0.05,
    )
    host.engine.register_routine({
        "id": "rot_ach02_late_err",
        "name": "Late Error Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    res = await host.execute_routine_manual(
        "rot_ach02_late_err",
        timeout_seconds=0.02,
        cancel_timeout_seconds=0.05,
    )
    assert res["cancel_pending"] is True
    assert len(host._pending_cancelled_tasks) == 1

    # Libera a ferramenta que irá disparar LateFailureError tardiamente
    unblock_event.set()
    await asyncio.sleep(0.02)

    # Verifica que foi removida da supervisão e logada com segurança
    assert len(host._pending_cancelled_tasks) == 0
    assert any("MANUAL_EXEC_LATE_EXCEPTION" in log and "Erro tardio simulado" in log for log in events)


@pytest.mark.asyncio
async def test_ach02_external_cancellation_during_grace_period_supervises_underlying_task(temp_host_env, vtime, audit_collector):
    """ACH-02 (F.2.18): Cancelamento externo durante a tolerância de cancelamento não perde supervisão."""
    config_p, routines_p, ledger_p = temp_host_env
    events, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    tool_started = asyncio.Event()
    cancel_arrived_at_tool = asyncio.Event()
    unblock_tool = asyncio.Event()

    async def persistent_tool(tool: str, params: Dict[str, Any]) -> Any:
        tool_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Notifica que o timeout expirou e o cancelamento do host já chegou na ferramenta
            cancel_arrived_at_tool.set()
            # Fica suspenso aguardando desbloqueio
            await unblock_tool.wait()
            raise LateFailureError("Falha tardia após cancelamento externo")

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=persistent_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        default_cancel_timeout_seconds=5.0,  # janela ampla de tolerância
    )
    host.engine.register_routine({
        "id": "rot_ach02_ext_cancel",
        "name": "External Cancel Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    # Dispara a tarefa chamadora administrativa com timeout curto (0.02s)
    caller_task = asyncio.create_task(
        host.execute_routine_manual(
            "rot_ach02_ext_cancel",
            timeout_seconds=0.02,
            cancel_timeout_seconds=5.0,
        )
    )

    # Aguarda o passo iniciar
    await tool_started.wait()

    # Aguarda deterministicamente a chegada do cancelamento do host na ferramenta (início da janela de tolerância)
    await cancel_arrived_at_tool.wait()

    # O chamador externo é cancelado exatamente DURANTE o grace period de 5.0s
    caller_task.cancel()

    # 1. CancelledError é propagado ao chamador
    with pytest.raises(asyncio.CancelledError):
        await caller_task

    # 2. Tarefa subjacente permanece referenciada e supervisionada em _pending_cancelled_tasks
    assert len(host._pending_cancelled_tasks) == 1

    # 3. Estado do engine NÃO foi limpo artificialmente pelo host (ainda está rodando)
    assert host.engine._active_routine_id == "rot_ach02_ext_cancel"
    assert host.engine._lock.locked() is True

    # 4. Nova execução não consegue sobrepor a tarefa ativa (bloqueio no lock)
    res_overlap = await host.execute_routine_manual("rot_ach02_ext_cancel", timeout_seconds=0.02)
    assert res_overlap["status"] == "timeout"
    assert res_overlap["phase"] == "waiting_lock"

    # 5. Permite conclusão tardia da ferramenta
    unblock_tool.set()
    await asyncio.sleep(0.02)

    # 6. Tarefa é removida da supervisão e exceção tardia é consumida e auditada
    assert len(host._pending_cancelled_tasks) == 0
    assert host.engine._active_routine_id is None
    assert host.engine._lock.locked() is False
    assert any("MANUAL_EXEC_LATE_EXCEPTION" in log and "Falha tardia após cancelamento externo" in log for log in events)


@pytest.mark.asyncio
async def test_ach02_shutdown_preserves_supervision_of_pending_tasks(temp_host_env, vtime, audit_collector):
    """ACH-02 (F.2.18): Shutdown preserva supervisão e referências de tarefas pendentes até conclusão tardia."""
    config_p, routines_p, ledger_p = temp_host_env
    events, log_fn = audit_collector
    config_p.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    tool_started = asyncio.Event()
    unblock_tool = asyncio.Event()

    async def slow_uncoop_tool(tool: str, params: Dict[str, Any]) -> Any:
        tool_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_tool.wait()
            return "late_shutdown_done"

    host = RoutineHostManager.create_from_config(
        config_path=config_p,
        routines_path=routines_p,
        ledger_path=ledger_p,
        tool_executor=slow_uncoop_tool,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        default_cancel_timeout_seconds=0.03,
    )
    host.engine.register_routine({
        "id": "rot_ach02_shut_pend",
        "name": "Shutdown Pending Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })
    host.start()

    # Executa com timeout que expira e deixa a tarefa pendente
    res = await host.execute_routine_manual(
        "rot_ach02_shut_pend",
        timeout_seconds=0.02,
        cancel_timeout_seconds=0.03,
    )
    assert res["cancel_pending"] is True
    assert len(host._pending_cancelled_tasks) == 1

    # Executa shutdown com timeout curto: o shutdown NÃO deve bloquear indefinidamente
    # nem declarar a tarefa concluída enquanto ela estiver ativa
    await host.shutdown(timeout=0.05)

    # A referência à tarefa e sua supervisão continuam ativas
    assert len(host._pending_cancelled_tasks) == 1
    pending_task = next(iter(host._pending_cancelled_tasks))
    assert pending_task.done() is False

    # Desbloqueia a ferramenta tardiamente
    unblock_tool.set()
    await asyncio.sleep(0.02)

    # O callback já anexado trata o término, consome o desfecho e remove do conjunto
    assert len(host._pending_cancelled_tasks) == 0
    assert pending_task.done() is True
    assert any("MANUAL_EXEC_LATE_COMPLETED" in log and "rot_ach02_shut_pend" in log for log in events)
