"""
tests/test_routine_scheduler.py — Suíte de Testes do RoutineScheduler (Etapa 4.2)

Testes 100% determinísticos com tempo virtual (relógio civil, relógio monotônico
e sleep virtuais injetados, sem sleep real nem chamadas de rede ou áudio).
"""

import ast
import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import pytest

from core.routine_engine import RoutineDefinition, RoutineEngine, RoutineStep
from core.routine_scheduler import RoutineScheduler, SchedulerState


class VirtualTimeHarness:
    """Harness determinístico para controle simultâneo de relógio civil, monotônico e sleep."""

    def __init__(self, start_civil: Optional[datetime] = None, start_mono: float = 1000.0):
        self.civil = start_civil or datetime(2026, 10, 25, 8, 0, 0)
        self.mono = start_mono
        self.sleep_calls: List[float] = []
        self.auto_advance: bool = False

    def get_civil(self) -> datetime:
        return self.civil

    def advance_civil(self, seconds: float) -> None:
        self.civil += timedelta(seconds=seconds)

    def set_civil(self, dt: datetime) -> None:
        self.civil = dt

    def get_mono(self) -> float:
        return self.mono

    def advance_mono(self, seconds: float) -> None:
        self.mono += seconds

    def advance(self, seconds: float) -> None:
        self.civil += timedelta(seconds=seconds)
        self.mono += seconds

    async def fake_sleep(self, seconds: float) -> None:
        self.sleep_calls.append(seconds)
        if self.auto_advance:
            self.advance(seconds)
        await asyncio.sleep(0)


@pytest.fixture
def temp_engine_paths(tmp_path):
    config_p = tmp_path / "config" / "routines.json"
    ledger_p = tmp_path / "memory" / "routines_ledger.json"
    return config_p, ledger_p


@pytest.fixture
def vtime():
    return VirtualTimeHarness()


@pytest.fixture
def audit_collector():
    logs: List[str] = []

    def _logger(msg: str):
        logs.append(msg)

    return logs, _logger


def _make_routine(
    r_id: str = "test_routine",
    trigger_type: str = "manual",
    sched_time: Optional[str] = None,
    tool: str = "get_current_time",
    enabled: bool = True,
) -> Dict[str, Any]:
    trigger: Dict[str, Any] = {"type": trigger_type}
    if sched_time:
        trigger["time"] = sched_time
    return {
        "id": r_id,
        "name": f"Routine {r_id}",
        "description": "Desc",
        "enabled": enabled,
        "trigger": trigger,
        "steps": [{"step_id": "s1", "tool": tool, "parameters": {}}],
    }


# ── Testes de Ciclo de Vida e Habilitação (B5 e B8) ──────────────────────────

@pytest.mark.asyncio
async def test_scheduler_disabled_by_default(temp_engine_paths, vtime, audit_collector):
    """B5: Scheduler nasce desligado por padrão; start() falha sem enable() prévio."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )

    assert scheduler.is_enabled is False
    assert scheduler.is_running is False
    started = scheduler.start()
    assert started is False
    assert scheduler.is_running is False
    assert any("START_IGNORED_DISABLED" in log for log in logs)

    # Após enable(), start() funciona normalmente
    scheduler.enable()
    assert scheduler.is_enabled is True
    started_ok = scheduler.start()
    assert started_ok is True
    assert scheduler.is_running is True

    await scheduler.stop()
    assert scheduler.is_running is False


@pytest.mark.asyncio
async def test_scheduler_lifecycle_full(temp_engine_paths, vtime, audit_collector):
    """B8: Ciclo completo: start, pause, resume, stop, shutdown."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()
    scheduler.start()
    assert scheduler.state == SchedulerState.RUNNING

    scheduler.pause()
    assert scheduler.is_paused is True

    scheduler.resume()
    assert scheduler.is_running is True

    await scheduler.stop()
    assert scheduler.state == SchedulerState.STOPPED

    await scheduler.shutdown()
    assert scheduler.is_shutdown is True

    # Start rejeitado após shutdown
    assert scheduler.start() is False


# ── Testes de Agendamento, Fila e Concorrência (B1, B4, B10) ─────────────────

@pytest.mark.asyncio
async def test_tick_periodic_without_busy_wait(temp_engine_paths, vtime, audit_collector):
    """B1: Loop executa tick e suspende via sleep_fn sem busy-wait."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        check_interval_seconds=2.0,
    )
    scheduler.enable()
    scheduler.start()

    # Deixa o loop rodar alguns ciclos assíncronos
    await asyncio.sleep(0.01)
    await scheduler.stop()

    assert len(vtime.sleep_calls) > 0
    assert vtime.sleep_calls[0] == 2.0


@pytest.mark.asyncio
async def test_schedule_dispatch_and_ledger_idempotency(temp_engine_paths, vtime, audit_collector):
    """B6 e B10: Disparo no horário exato, desfecho terminal e bloqueio de repetição via ledger."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "time_res",
        clock=vtime.get_civil,
    )
    r_data = _make_routine("sched_1", trigger_type="schedule", sched_time="08:00")
    engine.register_routine(r_data)

    vtime.set_civil(datetime(2026, 10, 25, 8, 0, 0))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        check_interval_seconds=1.0,
    )
    scheduler.enable()
    scheduler.start()

    await asyncio.sleep(0.05)
    await scheduler.stop()

    # Confirma desfecho terminal
    terminal_logs = [log for log in logs if "ROUTINE_TERMINAL_OUTCOME" in log]
    assert len(terminal_logs) == 1
    assert '"status": "executed"' in terminal_logs[0]

    # Reinício simulado do scheduler no mesmo minuto: não deve re-disparar
    scheduler2 = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler2.enable()
    scheduler2.start()
    await asyncio.sleep(0.02)
    await scheduler2.stop()

    # Nenhum novo disparo foi adicionado
    terminal_logs_after = [log for log in logs if "ROUTINE_TERMINAL_OUTCOME" in log]
    assert len(terminal_logs_after) == 1


@pytest.mark.asyncio
async def test_missed_schedules_not_retroactive(temp_engine_paths, vtime, audit_collector):
    """B10: Salto de relógio (máquina suspensa) não executa retroativamente horários perdidos."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=vtime.get_civil,
    )
    r_data = _make_routine("sched_missed", trigger_type="schedule", sched_time="08:00")
    engine.register_routine(r_data)

    # 07:55 -> Não dispara
    vtime.set_civil(datetime(2026, 10, 25, 7, 55, 0))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()
    scheduler.start()
    await asyncio.sleep(0.01)

    # Salto de relógio para 08:05 (máquina suspensa durante 08:00)
    vtime.set_civil(datetime(2026, 10, 25, 8, 5, 0))
    await asyncio.sleep(0.02)
    await scheduler.stop()

    # Não deve ter ocorrido disparo
    assert not any("ROUTINE_TERMINAL_OUTCOME" in log for log in logs)


@pytest.mark.asyncio
async def test_clock_jump_backwards_no_duplicate(temp_engine_paths, vtime, audit_collector):
    """B10: Salto de relógio para trás não gera repetição de rotina já executada."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=vtime.get_civil,
    )
    r_data = _make_routine("sched_jump_back", trigger_type="schedule", sched_time="08:00")
    engine.register_routine(r_data)

    # 08:00 -> Executa primeira vez
    vtime.set_civil(datetime(2026, 10, 25, 8, 0, 0))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()
    scheduler.start()
    await asyncio.sleep(0.02)

    # Salto temporal para trás (NTP sync ou ajuste) voltando para 08:00:15
    vtime.set_civil(datetime(2026, 10, 25, 8, 0, 15))
    await asyncio.sleep(0.02)
    await scheduler.stop()

    # Exatamente um disparo registrado
    terminal_logs = [log for log in logs if "ROUTINE_TERMINAL_OUTCOME" in log]
    assert len(terminal_logs) == 1


@pytest.mark.asyncio
async def test_queue_overflow_drop_audit(temp_engine_paths, vtime, audit_collector):
    """B4 e B6: Fila cheia (maxsize=5) descarta excedentes com auditoria queue_overflow_drop."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        max_queue_size=2,  # Configura fila pequena para teste determinístico
    )
    scheduler.enable()

    # Preenche manualmente a fila com 2 itens
    await scheduler._queue.put("r1")
    await scheduler._queue.put("r2")
    scheduler._pending_ids_in_queue.add("r1")
    scheduler._pending_ids_in_queue.add("r2")

    # Mock de tick retornando 2 rotinas novas (r3, r4) enquanto a fila já está no limite
    engine.tick = lambda now: ["r3", "r4"]

    scheduler.start()
    await asyncio.sleep(0.02)
    await scheduler.stop()

    # r3 e r4 devem ter gerado descarte auditado com status dropped_overflow
    drop_logs = [log for log in logs if "QUEUE_OVERFLOW_DROP" in log or "dropped_overflow" in log]
    assert len(drop_logs) >= 2


@pytest.mark.asyncio
async def test_one_routine_at_a_time(temp_engine_paths, vtime, audit_collector):
    """B4: Exatamente uma rotina executa por vez; segunda rotina aguarda."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    in_flight_count = 0
    max_concurrent = 0

    async def slow_dispatcher(tool, params):
        nonlocal in_flight_count, max_concurrent
        in_flight_count += 1
        max_concurrent = max(max_concurrent, in_flight_count)
        await asyncio.sleep(0.05)
        in_flight_count -= 1
        return "done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=slow_dispatcher)
    r1 = _make_routine("slow_1")
    r2 = _make_routine("slow_2")
    engine.register_routine(r1)
    engine.register_routine(r2)

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()

    # Enfileira ambas
    await scheduler._queue.put("slow_1")
    await scheduler._queue.put("slow_2")

    scheduler.start()
    await asyncio.sleep(0.15)
    await scheduler.stop()

    assert max_concurrent == 1


# ── Testes de Boot, Predicados e Adiamento (B2 e B3) ─────────────────────────

@pytest.mark.asyncio
async def test_boot_trigger_session_and_offline(temp_engine_paths, vtime, audit_collector):
    """B3: Boot só dispara com sessão conectada após 15s; em modo offline não dispara."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    session_connected = False

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=vtime.get_civil,
        is_session_connected=lambda: session_connected,
        boot_delay_seconds=15.0,
    )
    r_boot = _make_routine("boot_r", trigger_type="boot")
    engine.register_routine(r_boot)
    engine.notify_boot()

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()
    scheduler.start()

    # Offline (session_connected=False) mesmo após 20s -> Não dispara
    vtime.advance_civil(20)
    await asyncio.sleep(0.02)
    assert not any('"id": "boot_r"' in log and "ROUTINE_TERMINAL_OUTCOME" in log for log in logs)

    # Conecta sessão -> Dispara
    session_connected = True
    await asyncio.sleep(0.03)
    await scheduler.stop()

    assert any('"id": "boot_r"' in log and "ROUTINE_TERMINAL_OUTCOME" in log for log in logs)


@pytest.mark.asyncio
async def test_deferral_on_speech_and_tool_in_flight(temp_engine_paths, vtime, audit_collector):
    """B2: Disparo adiado enquanto houver fala ou ferramenta ativa, disparando ao liberar."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    speech_active = True
    tool_active = False

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=vtime.get_civil,
        is_speech_in_progress=lambda: speech_active,
        is_tool_in_flight=lambda: tool_active,
    )
    r_sched = _make_routine("sched_busy", trigger_type="schedule", sched_time="08:00")
    engine.register_routine(r_sched)
    vtime.set_civil(datetime(2026, 10, 25, 8, 0, 0))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()
    scheduler.start()

    # Fala ativa -> Adiado
    await asyncio.sleep(0.01)
    assert not any("ROUTINE_TERMINAL_OUTCOME" in log for log in logs)

    # Fala cessa, mas ferramenta entra em voo -> Ainda adiado
    speech_active = False
    tool_active = True
    await asyncio.sleep(0.01)
    assert not any("ROUTINE_TERMINAL_OUTCOME" in log for log in logs)

    # Ambos livres -> Dispara
    tool_active = False
    for _ in range(30):
        if any('"id": "sched_busy"' in log and "ROUTINE_TERMINAL_OUTCOME" in log for log in logs):
            break
        await asyncio.sleep(0.005)

    await scheduler.stop()

    assert any('"id": "sched_busy"' in log and "ROUTINE_TERMINAL_OUTCOME" in log for log in logs)


@pytest.mark.asyncio
async def test_deferral_expiration_audit(temp_engine_paths, vtime, audit_collector):
    """B2: Ocupação prolongada (>120s) expira adiamento com evento deferred_expired."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=vtime.get_civil,
        is_speech_in_progress=lambda: True,  # Host permanentemente ocupado
    )
    r_sched = _make_routine("sched_defer_exp", trigger_type="schedule", sched_time="08:00")
    engine.register_routine(r_sched)
    vtime.set_civil(datetime(2026, 10, 25, 8, 0, 0))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        deferral_expiration_seconds=120.0,
    )
    scheduler.enable()
    scheduler.start()
    await asyncio.sleep(0.01)

    # Avança o tempo monotônico além dos 120s de expiração
    vtime.advance_mono(125.0)
    for _ in range(30):
        if any("deferred_expired" in log for log in logs):
            break
        await asyncio.sleep(0.005)

    await scheduler.stop()

    assert any("deferred_expired" in log for log in logs)


# ── Testes de Kill Switch, Quarentena e Segurança (B7) ───────────────────────

@pytest.mark.asyncio
async def test_kill_switch_and_quarantine_block_dispatches(temp_engine_paths, vtime, audit_collector):
    """B7: Kill switch ou quarentena bloqueiam disparos e não são desativados pelo scheduler."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")
    engine.stop_all(reason="test_kill")

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    scheduler.enable()
    await scheduler._queue.put("routine_blocked")

    scheduler.start()
    await asyncio.sleep(0.02)
    await scheduler.stop()

    # Confirma que a rotina foi cancelada / bloqueada e o kill switch NÃO foi revertido
    assert engine._kill_switch_active is True
    assert any("kill_switch" in log for log in logs)


# ── Testes de Shutdown e Cancelamento Cooperativo (B8) ───────────────────────

@pytest.mark.asyncio
async def test_shutdown_cooperative_cancellation_no_orphan(temp_engine_paths, vtime, audit_collector):
    """B8: Shutdown cancela rotina em voo cooperativamente sem deixar tasks órfãs."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector
    step_cancelled = False

    async def cancellable_dispatcher(tool, params):
        nonlocal step_cancelled
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            step_cancelled = True
            raise
        return "done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=cancellable_dispatcher)
    r = _make_routine("long_routine")
    engine.register_routine(r)

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        shutdown_timeout_seconds=0.1,
    )
    scheduler.enable()
    await scheduler._queue.put("long_routine")

    scheduler.start()
    await asyncio.sleep(0.02)

    # Executa shutdown enquanto a rotina longa está ativa
    await scheduler.shutdown()
    assert scheduler._running_task is None
    assert scheduler.state == SchedulerState.SHUTDOWN
    assert any("SCHEDULER_SHUTDOWN_COMPLETE" in log for log in logs)


# ── Testes de Isolamento de Falhas e Auto-Pausa (B9) ─────────────────────────

@pytest.mark.asyncio
async def test_fault_isolation_and_auto_pause(temp_engine_paths, vtime, audit_collector):
    """B9: Exceções sucessivas não derrubam o host e causam auto-pausa após 5 falhas."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")
    fail_count = 0

    def failing_tick(now):
        nonlocal fail_count
        fail_count += 1
        raise RuntimeError("Simulated crash in tick()")

    engine.tick = failing_tick

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        consecutive_failure_threshold=5,
    )
    scheduler.enable()
    scheduler.start()

    for _ in range(100):
        if scheduler.is_paused and fail_count >= 5:
            break
        await asyncio.sleep(0.005)

    assert scheduler.is_paused is True
    assert fail_count >= 5
    assert any("SCHEDULER_AUTO_PAUSED_CONSECUTIVE_FAILURES" in log for log in logs)

    await scheduler.stop()


# ── Testes de Mascaramento e Proibições Arquiteturais ────────────────────────

def test_audit_sensitive_masking(audit_collector):
    """Garante que credenciais e dados confidenciais são mascarados no log do scheduler."""
    logs, log_fn = audit_collector
    engine = None  # Não necessário para teste de log direto

    scheduler = RoutineScheduler(
        engine=engine,
        audit_logger=log_fn,
    )
    scheduler.log_audit("TEST_SECRET", {
        "api_key": "AIzaSySecretApiKey1234567890",
        "email": "user@example.com",
    })

    assert len(logs) == 1
    assert "AIza[REDACTED]" in logs[0]
    assert "[EMAIL_REDACTED]" in logs[0]


def test_no_prohibited_imports_or_eval():
    """Garante a ausência estrita de importações de main, ui, PyQt6, eval, exec, subprocess."""
    scheduler_file = Path("core") / "routine_scheduler.py"
    assert scheduler_file.exists()
    content = scheduler_file.read_text(encoding="utf-8")

    tree = ast.parse(content)

    for node in ast.walk(tree):
        # Verifica importações
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in ("main", "ui", "PyQt6", "subprocess")
        elif isinstance(node, ast.ImportFrom):
            assert node.module not in ("main", "ui", "PyQt6", "subprocess")
            if node.module:
                assert not node.module.startswith("PyQt6")

        # Verifica chamadas a eval / exec
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in ("eval", "exec")


# ── Testes de Contrato e Fail-Closed da Etapa 4.3 Fase B (H3, H4) ─────────────

@pytest.mark.asyncio
async def test_scheduler_fail_closed_on_contract_violation(vtime, audit_collector):
    """H3 / H4: Scheduler fail-closed se engine não possuir is_killed/is_quarantined ou lançar exceção."""
    logs, log_fn = audit_collector

    class BrokenEngineMissingProps:
        def tick(self, now):
            return ["dummy_routine"]

        async def execute_routine(self, r_id):
            return {"status": "completed"}

    class BrokenEngineRaisingProps:
        @property
        def is_killed(self):
            raise RuntimeError("Engine prop is_killed crash")

        @property
        def is_quarantined(self):
            return False

        def tick(self, now):
            return ["dummy_routine"]

        async def execute_routine(self, r_id):
            return {"status": "completed"}

    # 1. Engine sem as propriedades
    engine_missing = BrokenEngineMissingProps()
    sched1 = RoutineScheduler(
        engine=engine_missing,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    sched1.enable()
    await sched1._queue.put("r_missing")
    sched1.start()
    await asyncio.sleep(0.02)
    await sched1.stop()

    # Bloqueou sem disparar e auditou engine_contract_violation
    assert any("engine_contract_violation" in log for log in logs)
    assert any("ROUTINE_TERMINAL_OUTCOME" in log and "cancelled" in log for log in logs)

    # 2. Engine que lança exceção nas propriedades
    logs.clear()
    engine_raising = BrokenEngineRaisingProps()
    sched2 = RoutineScheduler(
        engine=engine_raising,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
    )
    sched2.enable()
    await sched2._queue.put("r_raising")
    sched2.start()
    await asyncio.sleep(0.02)
    await sched2.stop()

    assert any("engine_contract_violation" in log for log in logs)
    assert any("ROUTINE_TERMINAL_OUTCOME" in log and "cancelled" in log for log in logs)


def test_contract_scheduler_no_private_engine_access_or_reversal():
    """H4 / Gate 5: Verifica que o RoutineScheduler não acessa atributos privados do engine nem reverte travas."""
    scheduler_file = Path("core") / "routine_scheduler.py"
    assert scheduler_file.exists()
    content = scheduler_file.read_text(encoding="utf-8")

    tree = ast.parse(content)

    # Varre nós procurando acessos a atributos
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            # Se acessa atributo de self.engine ou engine
            if isinstance(node.value, ast.Attribute) and node.value.attr == "engine":
                assert not node.attr.startswith("_"), f"Scheduler acessa atributo privado do engine: {node.attr}"
                assert node.attr not in ("clear_quarantine", "resume_from_kill_switch", "lift_quarantine_with_approval"), (
                    f"Scheduler chama método proibido que reverte travas do engine: {node.attr}"
                )
            elif isinstance(node.value, ast.Name) and node.value.id == "engine":
                assert not node.attr.startswith("_"), f"Scheduler acessa atributo privado do engine: {node.attr}"
                assert node.attr not in ("clear_quarantine", "resume_from_kill_switch", "lift_quarantine_with_approval"), (
                    f"Scheduler chama método proibido que reverte travas do engine: {node.attr}"
                )


# ==============================================================================
# TESTES DE REGRESSÃO ACH-05: CICLO DE VIDA E SUPERVISÃO DO SCHEDULER (F.2.23)
# ==============================================================================


@pytest.mark.asyncio
async def test_ach05a_shutdown_uncooperative_task_bounded_wait_and_supervision(temp_engine_paths, vtime, audit_collector):
    """ACH-05-A/D: Shutdown com tarefa não cooperativa retorna dentro do prazo delimitado e supervisiona."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()
    unblock_event = asyncio.Event()

    async def uncooperative_dispatcher(tool, params):
        task_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
            return "late_done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=uncooperative_dispatcher)
    r = _make_routine("uncoop_routine")
    engine.register_routine(r)

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        shutdown_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("uncoop_routine")

    scheduler.start()
    await task_started.wait()

    # Executa shutdown enquanto a rotina não cooperativa está ativa
    # Deve retornar delimitadamente sem bloquear indefinidamente
    await scheduler.shutdown()
    assert scheduler.state == SchedulerState.SHUTDOWN
    assert len(scheduler._pending_cancelled_tasks) == 1
    assert any("SHUTDOWN_CANCEL_TIMEOUT" in log for log in logs)

    # Libera a tarefa tardiamente
    unblock_event.set()
    await asyncio.sleep(0.02)

    # Tarefa concluída e removida da supervisão
    assert len(scheduler._pending_cancelled_tasks) == 0
    assert any("SCHEDULER_LATE_COMPLETED" in log for log in logs)


class LateFailureError(BaseException):
    """Exceção base para testar término tardio anômalo que ultrapassa Exception."""
    pass


@pytest.mark.asyncio
async def test_ach05d_supervision_observes_late_exception(temp_engine_paths, vtime, audit_collector):
    """ACH-05-D: Exceção tardia em tarefa cancelada do scheduler é observada sem gerar unhandled exception."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()
    unblock_event = asyncio.Event()

    async def failing_dispatcher(tool, params):
        task_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
            raise LateFailureError("Erro tardio simulado no scheduler")

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=failing_dispatcher)
    r = _make_routine("failing_routine")
    engine.register_routine(r)

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        shutdown_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("failing_routine")

    scheduler.start()
    await task_started.wait()

    # Executa shutdown
    await scheduler.shutdown()
    assert len(scheduler._pending_cancelled_tasks) == 1

    # Libera para que dispare a exceção tardiamente
    unblock_event.set()
    await asyncio.sleep(0.02)

    # Exceção tardia consumida e logada com sucesso
    assert len(scheduler._pending_cancelled_tasks) == 0
    assert any("SCHEDULER_LATE_EXCEPTION" in log and "Erro tardio simulado" in log for log in logs)


@pytest.mark.asyncio
async def test_ach05c_stop_cancels_running_task_and_preserves_queue(temp_engine_paths, vtime, audit_collector):
    """ACH-05-C: stop() cancela e supervisiona tarefa ativa, preservando itens na fila sem descartar."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    r1_started = asyncio.Event()
    unblock_r1 = asyncio.Event()

    async def stopping_dispatcher(tool, params):
        r1_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_r1.wait()
            return "r1_done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=stopping_dispatcher)
    engine.register_routine(_make_routine("rot_active"))
    engine.register_routine(_make_routine("rot_queued"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("rot_active")
    scheduler._pending_ids_in_queue.add("rot_active")
    await scheduler._queue.put("rot_queued")
    scheduler._pending_ids_in_queue.add("rot_queued")

    scheduler.start()
    await r1_started.wait()

    # Interrompe o agendador via stop()
    await scheduler.stop()

    # 1. Estado é STOPPED (não SHUTDOWN)
    assert scheduler.state == SchedulerState.STOPPED
    # 2. Tarefa ativa foi cancelada e movida para supervisão
    assert len(scheduler._pending_cancelled_tasks) == 1
    # 3. Fila permanece preservada com o item seguinte
    assert scheduler._queue.qsize() == 1
    assert "rot_queued" in scheduler._pending_ids_in_queue

    # 4. Libera a tarefa e verifica término limpo
    unblock_r1.set()
    await asyncio.sleep(0.02)
    assert len(scheduler._pending_cancelled_tasks) == 0


@pytest.mark.asyncio
async def test_ach05_repeated_stop_and_shutdown_idempotency(temp_engine_paths, vtime, audit_collector):
    """ACH-05: Chamadas repetidas a stop() e shutdown() são idempotentes e seguras."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()
    unblock_event = asyncio.Event()

    async def repeat_dispatcher(tool, params):
        task_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
            return "ok"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=repeat_dispatcher)
    engine.register_routine(_make_routine("rot_repeat"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        shutdown_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("rot_repeat")

    scheduler.start()
    await task_started.wait()

    # Repetidas chamadas a stop
    await scheduler.stop()
    await scheduler.stop()
    assert scheduler.state == SchedulerState.STOPPED
    assert len(scheduler._pending_cancelled_tasks) == 1

    # Repetidas chamadas a shutdown
    await scheduler.shutdown()
    await scheduler.shutdown()
    assert scheduler.state == SchedulerState.SHUTDOWN
    assert len(scheduler._pending_cancelled_tasks) == 1

    # Desbloqueia e finaliza ordenadamente
    unblock_event.set()
    await asyncio.sleep(0.02)
    assert len(scheduler._pending_cancelled_tasks) == 0


@pytest.mark.asyncio
async def test_ach05_serialization_pending_task_blocks_next_dispatch(temp_engine_paths, vtime, audit_collector):
    """ACH-05: Tarefa antiga ainda ativa impede indevido disparo de nova rotina agendada."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    r1_started = asyncio.Event()
    unblock_r1 = asyncio.Event()
    r2_executed = False

    async def serial_dispatcher(tool, params):
        nonlocal r2_executed
        if not r1_started.is_set():
            r1_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await unblock_r1.wait()
                return "r1_done"
        else:
            r2_executed = True
            return "r2_done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=serial_dispatcher)
    engine.register_routine(_make_routine("r1"))
    engine.register_routine(_make_routine("r2"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        cancel_timeout_seconds=0.03,
        check_interval_seconds=0.01,
    )
    scheduler.enable()
    await scheduler._queue.put("r1")
    await scheduler._queue.put("r2")

    scheduler.start()
    await r1_started.wait()

    # Interrompe o agendador: r1 entra em cancelamento pendente
    await scheduler.stop()
    assert len(scheduler._pending_cancelled_tasks) == 1

    # Reinicia o scheduler: r1 continua rodando em background
    scheduler.start()
    await asyncio.sleep(0.03)

    # Como r1 ainda está ativo em supervisão, r2 NÃO deve ter sido despachado
    assert r2_executed is False
    assert scheduler._queue.qsize() == 1

    # Agora libera r1 para concluir
    unblock_r1.set()
    await asyncio.sleep(0.05)

    # r1 concluiu e liberou a supervisão; r2 agora é despachado e conclui
    assert len(scheduler._pending_cancelled_tasks) == 0
    assert r2_executed is True
    assert scheduler._queue.qsize() == 0

    await scheduler.shutdown()


# ==============================================================================
# TESTES DE REGRESSÃO ACH-05-B: TIMEOUT GLOBAL DE ROTINAS AGENDADAS (F.2.30)
# ==============================================================================


def test_ach05b_config_validation(temp_engine_paths):
    """ACH-05-B: Validação estrita do parâmetro routine_timeout_seconds."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    # 1. Padrão None
    sched_default = RoutineScheduler(engine=engine)
    assert sched_default.routine_timeout_seconds is None

    # 2. None explícito
    sched_none = RoutineScheduler(engine=engine, routine_timeout_seconds=None)
    assert sched_none.routine_timeout_seconds is None

    # 3. Valores válidos
    sched_float = RoutineScheduler(engine=engine, routine_timeout_seconds=30.0)
    assert sched_float.routine_timeout_seconds == 30.0

    sched_int = RoutineScheduler(engine=engine, routine_timeout_seconds=15)
    assert sched_int.routine_timeout_seconds == 15.0

    # 4. Valores inválidos rejeitados com ValueError
    invalid_values = [
        True,
        False,
        "30",
        "invalid",
        0,
        0.0,
        -1,
        -10.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        [],
        {},
    ]
    for val in invalid_values:
        with pytest.raises(ValueError):
            RoutineScheduler(engine=engine, routine_timeout_seconds=val)


@pytest.mark.asyncio
async def test_ach05b_routine_completes_within_timeout(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Rotina que conclui dentro do timeout não sofre cancelamento e emite status executed."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    async def fast_dispatcher(tool, params):
        return "fast_result"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=fast_dispatcher)
    engine.register_routine(_make_routine("fast_routine"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=0.1,
    )
    scheduler.enable()
    await scheduler._queue.put("fast_routine")

    scheduler.start()
    await asyncio.sleep(0.03)

    assert not any("SCHEDULER_ROUTINE_TIMEOUT" in log for log in logs)
    assert any("ROUTINE_TERMINAL_OUTCOME" in log and '"status": "executed"' in log for log in logs)
    assert scheduler._consecutive_failures == 0

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_routine_cooperative_timeout(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Rotina cooperativa que excede o timeout global é cancelada e logada com status failed."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()

    async def cooperative_dispatcher(tool, params):
        task_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "cooperative_cancelled"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=cooperative_dispatcher)
    engine.register_routine(_make_routine("coop_routine"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("coop_routine")

    scheduler.start()
    await task_started.wait()

    # Aguarda o timeout disparar e o cancelamento concluir cooperativamente
    await asyncio.sleep(0.08)

    assert any("SCHEDULER_ROUTINE_TIMEOUT" in log and "coop_routine" in log for log in logs)
    assert any("ROUTINE_TERMINAL_OUTCOME" in log and '"event": "routine_execution_timeout"' in log for log in logs)
    assert scheduler._consecutive_failures == 1
    assert len(scheduler._pending_cancelled_tasks) == 0

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_routine_uncooperative_timeout_supervision(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Rotina não cooperativa que excede o timeout é transferida para supervisão contínua."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()
    unblock_event = asyncio.Event()

    async def uncooperative_dispatcher(tool, params):
        task_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await unblock_event.wait()
            return "late_done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=uncooperative_dispatcher)
    engine.register_routine(_make_routine("uncoop_timeout_rot"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("uncoop_timeout_rot")

    scheduler.start()
    await task_started.wait()

    # Aguarda a expiração do timeout e da tolerância de cancelamento (0.03 + 0.03)
    await asyncio.sleep(0.09)

    # Tarefa deve estar em supervisão contínua
    assert any("SCHEDULER_ROUTINE_TIMEOUT" in log for log in logs)
    assert any("routine_execution_timeout" in log for log in logs)
    assert scheduler._consecutive_failures == 1
    assert len(scheduler._pending_cancelled_tasks) == 1
    assert scheduler._has_active_tasks() is True

    # Desbloqueia e verifica a conclusão tardia auditada
    unblock_event.set()
    await asyncio.sleep(0.03)
    assert len(scheduler._pending_cancelled_tasks) == 0
    assert any("SCHEDULER_LATE_COMPLETED" in log for log in logs)

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_uncooperative_task_blocks_next_dispatch(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Tarefa retida em supervisão após timeout impede despacho de rotina seguinte na fila."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    r1_started = asyncio.Event()
    unblock_r1 = asyncio.Event()
    r2_executed = False

    async def blocking_dispatcher(tool, params):
        nonlocal r2_executed
        if not r1_started.is_set():
            r1_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await unblock_r1.wait()
                return "r1_late"
        else:
            r2_executed = True
            return "r2_done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=blocking_dispatcher)
    engine.register_routine(_make_routine("rot_timeout"))
    engine.register_routine(_make_routine("rot_next"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
        check_interval_seconds=0.01,
    )
    scheduler.enable()
    await scheduler._queue.put("rot_timeout")
    await scheduler._queue.put("rot_next")

    scheduler.start()
    await r1_started.wait()

    # Aguarda o timeout da rotina 1 e o cancel timeout (0.03s + 0.03s)
    await asyncio.sleep(0.09)
    assert len(scheduler._pending_cancelled_tasks) == 1

    # Enquanto r1 está atrasada em supervisão, r2 NÃO pode ser despachada
    assert r2_executed is False
    assert scheduler._queue.qsize() == 1

    # Desbloqueia r1
    unblock_r1.set()
    await asyncio.sleep(0.05)

    # Com r1 concluída, r2 agora deve ser despachada e concluída
    assert len(scheduler._pending_cancelled_tasks) == 0
    assert r2_executed is True
    assert scheduler._queue.qsize() == 0

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_consecutive_timeouts_trigger_auto_pause(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Múltiplos timeouts consecutivos incrementam falhas e acionam auto-pausa."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    async def hanging_dispatcher(tool, params):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "cancelled"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=hanging_dispatcher)
    engine.register_routine(_make_routine("hang_r1"))
    engine.register_routine(_make_routine("hang_r2"))
    engine.register_routine(_make_routine("hang_r3"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=0.02,
        cancel_timeout_seconds=0.01,
        check_interval_seconds=0.01,
        consecutive_failure_threshold=3,
    )
    scheduler.enable()
    await scheduler._queue.put("hang_r1")
    await scheduler._queue.put("hang_r2")
    await scheduler._queue.put("hang_r3")

    scheduler.start()

    # Aguarda tempo suficiente para as 3 rotinas expirarem consecutivamente (3 * ~0.04s)
    await asyncio.sleep(0.20)

    # Deve atingir o limiar e auto-pausar
    assert scheduler.state == SchedulerState.PAUSED
    assert scheduler._consecutive_failures == 3
    assert any("SCHEDULER_AUTO_PAUSED_CONSECUTIVE_FAILURES" in log for log in logs)

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_stop_and_shutdown_during_routine_timeout(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Cancelamento externo por stop()/shutdown() durante execução com timeout emite routine_task_cancelled."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()

    async def waiting_dispatcher(tool, params):
        task_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return "stopped"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=waiting_dispatcher)
    engine.register_routine(_make_routine("rot_external_cancel"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=5.0,  # Timeout longo para garantir que não expire
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("rot_external_cancel")

    scheduler.start()
    await task_started.wait()

    # Interrompe externamente via stop() antes do timeout
    await scheduler.stop()

    # Não deve emitir SCHEDULER_ROUTINE_TIMEOUT
    assert not any("SCHEDULER_ROUTINE_TIMEOUT" in log for log in logs)
    # Deve emitir ROUTINE_TERMINAL_OUTCOME como routine_task_cancelled
    assert any("routine_task_cancelled" in log for log in logs)
    assert scheduler.state == SchedulerState.STOPPED
    assert scheduler._consecutive_failures == 0

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_routine_completes_at_timeout_boundary(temp_engine_paths, vtime, audit_collector):
    """ACH-05-B: Condição de corrida na borda: rotina que conclui no momento do timeout tem resultado aceito."""
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    boundary_event = asyncio.Event()

    async def boundary_dispatcher(tool, params):
        await boundary_event.wait()
        return "boundary_ok"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=boundary_dispatcher)
    engine.register_routine(_make_routine("boundary_rot"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("boundary_rot")

    scheduler.start()
    # Libera imediatamente na janela do timeout
    boundary_event.set()
    await asyncio.sleep(0.05)

    assert not any("SCHEDULER_ROUTINE_TIMEOUT" in log for log in logs)
    assert any("ROUTINE_TERMINAL_OUTCOME" in log and '"status": "executed"' in log for log in logs)
    assert scheduler._consecutive_failures == 0

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_ach05b_manual_execution_not_affected_by_scheduler_timeout(temp_engine_paths):
    """ACH-05-B: Execução direta no engine/host não é delimitada pelo timeout do scheduler."""
    config_p, ledger_p = temp_engine_paths

    async def slow_manual_dispatcher(tool, params):
        await asyncio.sleep(0.05)
        return "manual_ok"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=slow_manual_dispatcher)
    engine.register_routine(_make_routine("manual_rot"))

    scheduler = RoutineScheduler(
        engine=engine,
        routine_timeout_seconds=0.01,  # Timeout curto no scheduler
    )
    # A execução direta no engine não passa pelo scheduler e não sofre timeout do scheduler
    rep = await engine.execute_routine("manual_rot")
    assert rep["status"] == "completed"


@pytest.mark.asyncio
async def test_ach05b_shutdown_during_routine_execution_with_global_timeout(
    temp_engine_paths, vtime, audit_collector
):
    """ACH-05-B / M-01: shutdown() concorrente durante execução de rotina com timeout global.

    Verifica que:
    1. O encerramento externo via shutdown() cancela a rotina em execução sem classificar
       o cancelamento como timeout (sem SCHEDULER_ROUTINE_TIMEOUT nem routine_execution_timeout).
    2. O motor tem stop_all acionado (is_killed == True).
    3. O estado final é SHUTDOWN e _running_task é limpo para None.
    4. Tarefas canceladas são supervisionadas sem orfandade (pending_cancelled_tasks esvaziado).
    5. Não há resultados terminais duplicados para o mesmo desfecho (cada evento terminal é único).
    6. Primitivas de controle assíncrono são liberadas em bloco try/finally defensivo.
    """
    config_p, ledger_p = temp_engine_paths
    logs, log_fn = audit_collector

    task_started = asyncio.Event()
    unblock_task = asyncio.Event()

    async def controlled_dispatcher(tool, params):
        task_started.set()
        try:
            await unblock_task.wait()
            return "controlled_done"
        except asyncio.CancelledError:
            raise

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=controlled_dispatcher)
    engine.register_routine(_make_routine("rot_concurrent_shutdown"))

    scheduler = RoutineScheduler(
        engine=engine,
        clock=vtime.get_civil,
        monotonic_clock=vtime.get_mono,
        sleep_fn=vtime.fake_sleep,
        audit_logger=log_fn,
        routine_timeout_seconds=5.0,  # Timeout global longo para assegurar que não expire
        shutdown_timeout_seconds=0.03,
        cancel_timeout_seconds=0.03,
    )
    scheduler.enable()
    await scheduler._queue.put("rot_concurrent_shutdown")

    try:
        scheduler.start()
        # Aguarda a rotina efetivamente iniciar
        await task_started.wait()

        # Invoca shutdown() concorrentemente enquanto a rotina está em execução com timeout ativo
        await scheduler.shutdown()

        # 1. Contrato de encerramento do scheduler e do engine
        assert scheduler.state == SchedulerState.SHUTDOWN
        assert scheduler._running_task is None
        assert engine.is_killed is True

        # 2. Cancelamento externo NÃO é classificado como routine_execution_timeout
        assert not any("SCHEDULER_ROUTINE_TIMEOUT" in log for log in logs)
        assert not any("routine_execution_timeout" in log for log in logs)

        # 3. Cancelamento externo registrado adequadamente como routine_task_cancelled
        cancelled_outcomes = [
            log for log in logs
            if "ROUTINE_TERMINAL_OUTCOME" in log and "routine_task_cancelled" in log
        ]
        assert len(cancelled_outcomes) == 1

        # 4. Ausência de desfechos terminais duplicados para o mesmo evento/motivo
        terminal_logs = [log for log in logs if "ROUTINE_TERMINAL_OUTCOME" in log]
        reasons_and_events = []
        for log_line in terminal_logs:
            parsed = json.loads(log_line.split("| ", 1)[1])
            key = parsed.get("reason") or parsed.get("event")
            assert key not in reasons_and_events, f"Desfecho terminal duplicado detectado: {key}"
            reasons_and_events.append(key)

        # 5. Supervisão completa e nenhuma tarefa órfã
        assert len(scheduler._pending_cancelled_tasks) == 0
        assert scheduler._has_active_tasks() is False
        assert scheduler._consecutive_failures == 0
        assert any("SCHEDULER_SHUTDOWN_START" in log for log in logs)
        assert any("SCHEDULER_SHUTDOWN_COMPLETE" in log for log in logs)

    finally:
        # Liberação defensiva para garantir que nenhuma corotina fique pendente se uma asserção falhar
        unblock_task.set()
        if scheduler.state != SchedulerState.SHUTDOWN:
            await scheduler.shutdown()
