"""
tests/test_routine_engine.py — Suíte de testes unitários para o RoutineEngine (Etapa 4.1)

Testes determinísticos sem rede, áudio ou tempo real.
Utiliza injeção de despachante falso, relógio mockado e confirmação controlada.
"""

import ast
import asyncio
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.routine_engine import (
    ALLOWLIST_V1,
    RoutineDefinition,
    RoutineEngine,
    RoutineQuarantineError,
    RoutineSecurityError,
    RoutineStep,
    RoutineValidationError,
    mask_sensitive_data,
)


@pytest.fixture
def temp_engine_paths(tmp_path):
    config_p = tmp_path / "config" / "routines.json"
    ledger_p = tmp_path / "memory" / "routines_ledger.json"
    return config_p, ledger_p


@pytest.fixture
def fake_clock():
    current_time = datetime(2026, 10, 24, 8, 0, 0)

    def _get_time():
        return current_time

    def _set_time(dt):
        nonlocal current_time
        current_time = dt

    def _advance_seconds(s):
        nonlocal current_time
        current_time += timedelta(seconds=s)

    return _get_time, _set_time, _advance_seconds


def test_mask_sensitive_data():
    """Valida o mascaramento recursivo de chaves, tokens, emails e caminhos de usuário."""
    raw = {
        "api_key": "AIzaSyDummyTestKeyForMaskingVerification12345",
        "gh_token": "ghp_123456789012345678901234567890123456",
        "auth": "Bearer secret_bearer_token_abc_123",
        "email": "user@example.com",
        "path": r"C:\Users\andre\Desktop\project",
        "safe_int": 42,
    }
    masked = mask_sensitive_data(raw)
    assert masked["api_key"] == "AIza[REDACTED]"
    assert masked["gh_token"] == "ghp_[REDACTED]"
    assert masked["auth"] == "Bearer [REDACTED]"
    assert masked["email"] == "[EMAIL_REDACTED]"
    assert masked["path"] == "[USER_PATH_REDACTED]"
    assert masked["safe_int"] == 42


def test_schema_valid_and_invalid():
    """Valida esquemas JSON corretos e rejeição de estruturas inválidas."""
    # Válido
    valid_data = {
        "id": "valid_routine_1",
        "name": "Rotina Teste",
        "description": "Desc",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}}
        ],
    }
    r = RoutineDefinition.from_dict(valid_data)
    assert r.id == "valid_routine_1"
    assert len(r.steps) == 1

    # ID inválido
    with pytest.raises(RoutineValidationError, match="ID de rotina inválido"):
        RoutineDefinition.from_dict({**valid_data, "id": "invalid id with spaces!"})

    # Sem passos
    with pytest.raises(RoutineValidationError, match="deve conter pelo menos um passo"):
        RoutineDefinition.from_dict({**valid_data, "steps": []})

    # Gatilho desconhecido
    with pytest.raises(RoutineValidationError, match="Tipo de gatilho desconhecido"):
        RoutineDefinition.from_dict({**valid_data, "trigger": {"type": "cosmic_ray"}})


def test_allowlist_and_unknown_tools():
    """Ferramentas fora da allowlist e desconhecidas são sumariamente rejeitadas (D7)."""
    base_data = {
        "id": "allowlist_test",
        "name": "Allowlist Test",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "unknown_tool_xyz", "parameters": {}}
        ],
    }
    with pytest.raises(RoutineValidationError, match="recusada pela allowlist"):
        RoutineDefinition.from_dict(base_data)

    # Ferramenta externa perigosa fora da allowlist v1
    base_data["steps"][0]["tool"] = "dev_agent"
    with pytest.raises(RoutineValidationError, match="recusada pela allowlist"):
        RoutineDefinition.from_dict(base_data)


def test_sensitive_tools_policy():
    """screen_process e close_camera exigem allow_sensitive e são proibidas em gatilhos automáticos (D7)."""
    # 1. Sem allow_sensitive: recusado
    data = {
        "id": "sensitive_test",
        "name": "Sensitive Test",
        "allow_sensitive": False,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "screen_process", "parameters": {"text": "ver"}}
        ],
    }
    with pytest.raises(RoutineValidationError, match="requer 'allow_sensitive=true'"):
        RoutineDefinition.from_dict(data)

    # 2. Com allow_sensitive em gatilho manual: aceito
    data["allow_sensitive"] = True
    r = RoutineDefinition.from_dict(data)
    assert r.allow_sensitive is True

    # 3. Com allow_sensitive em gatilho automático (boot ou schedule): terminantemente proibido
    data["trigger"] = {"type": "schedule", "time": "08:00"}
    with pytest.raises(RoutineValidationError, match="terminantemente proibida em gatilhos automáticos"):
        RoutineDefinition.from_dict(data)

    data["trigger"] = {"type": "boot"}
    with pytest.raises(RoutineValidationError, match="terminantemente proibida em gatilhos automáticos"):
        RoutineDefinition.from_dict(data)


def test_on_error_continue_policy():
    """on_error='continue' só é admitido se todas as ferramentas forem de leitura (D3)."""
    # Permitido: todas de leitura
    data = {
        "id": "continue_ok",
        "name": "Continue OK",
        "on_error": "continue",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}},
            {"step_id": "s2", "tool": "weather_report", "parameters": {"city": "São Luís"}},
        ],
    }
    r = RoutineDefinition.from_dict(data)
    assert r.on_error == "continue"

    # Recusado: inclui ferramenta com efeito colateral (open_app ou window_manager)
    data["steps"].append({"step_id": "s3", "tool": "open_app", "parameters": {"app_name": "notepad"}})
    with pytest.raises(RoutineValidationError, match="não é Somente Leitura"):
        RoutineDefinition.from_dict(data)


def test_created_via_voice_is_disabled(temp_engine_paths):
    """Rotinas criadas por API de voz nascem obrigatoriamente desabilitadas (D6)."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    data = {
        "id": "voice_routine",
        "name": "Criada por Voz",
        "enabled": True,  # mesmo que tente vir como True
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    r = engine.register_routine(data, created_via_voice=True)
    assert r.enabled is False


@pytest.mark.asyncio
async def test_dry_run_does_not_dispatch(temp_engine_paths):
    """Modo dry-run valida passos sem chamar o despachante real de ferramentas."""
    config_p, ledger_p = temp_engine_paths
    dispatched = []

    def mock_dispatcher(tool, params):
        dispatched.append(tool)
        return "real_result"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=mock_dispatcher)
    data = {
        "id": "dry_run_test",
        "name": "Dry Run Test",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}},
            {"step_id": "s2", "tool": "system_status", "parameters": {}},
        ],
    }
    engine.register_routine(data)

    report = await engine.execute_routine("dry_run_test", dry_run=True)
    assert report["status"] == "completed"
    assert report["dry_run"] is True
    assert len(dispatched) == 0  # Despachante real não foi acionado
    assert "[DRY_RUN]" in report["steps"][0]["output"]


@pytest.mark.asyncio
async def test_step_timeout_and_abort(temp_engine_paths):
    """Passo que excede o timeout aborta a rotina por padrão (D3)."""
    config_p, ledger_p = temp_engine_paths

    async def slow_dispatcher(tool, params):
        await asyncio.sleep(0.5)
        return "done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=slow_dispatcher)
    data = {
        "id": "timeout_routine",
        "name": "Timeout Routine",
        "enabled": True,
        "on_error": "abort",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}, "timeout_s": 0.05},
            {"step_id": "s2", "tool": "system_status", "parameters": {}, "timeout_s": 1.0},
        ],
    }
    engine.register_routine(data)

    report = await engine.execute_routine("timeout_routine")
    assert report["status"] == "failed"
    assert len(report["steps"]) == 1  # Abortou antes de s2
    assert "Timeout após 0.05s" in report["steps"][0]["error"]


@pytest.mark.asyncio
async def test_kill_switch_mid_execution(temp_engine_paths):
    """Kill switch global interrompe cooperativamente a rotina em andamento."""
    config_p, ledger_p = temp_engine_paths

    async def step_dispatcher(tool, params):
        if tool == "get_current_time":
            # Aciona o kill switch durante o passo 1
            engine.stop_all(reason="test_stop")
        return "ok"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=step_dispatcher)
    data = {
        "id": "kill_routine",
        "name": "Kill Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}},
            {"step_id": "s2", "tool": "system_status", "parameters": {}},
        ],
    }
    engine.register_routine(data)

    report = await engine.execute_routine("kill_routine")
    assert report["status"] == "cancelled"
    assert len(report["steps"]) == 1  # Passo 2 não chegou a ser executado


@pytest.mark.asyncio
async def test_confirmation_timeout_60s_and_cancelled(temp_engine_paths):
    """Confirmação sem resposta em 60 s cancela com segurança (D1)."""
    config_p, ledger_p = temp_engine_paths

    def mock_gate_timeout(key, title, detail, on_confirm):
        # Simula ausência de resposta humana (nunca chama on_confirm)
        pass

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "done",
        confirm_gate=mock_gate_timeout,
    )
    data = {
        "id": "confirm_timeout_test",
        "name": "Confirm Timeout",
        "enabled": True,
        "allow_sensitive": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "screen_process", "parameters": {"text": "ver"}},
        ],
    }
    engine.register_routine(data)

    # Executa mockando um timeout curto de confirmação para o teste
    res = await engine._execute_step(engine.get_routine("confirm_timeout_test"), engine.get_routine("confirm_timeout_test").steps[0], dry_run=False)
    assert res["status"] == "cancelled"
    assert "expirada em 60s" in res["output"]


@pytest.mark.asyncio
async def test_confirmation_approved(temp_engine_paths):
    """Confirmação aprovada permite o avanço do passo."""
    config_p, ledger_p = temp_engine_paths

    def mock_gate_approved(key, title, detail, on_confirm):
        on_confirm()

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "tela_ok",
        confirm_gate=mock_gate_approved,
    )
    data = {
        "id": "confirm_ok_test",
        "name": "Confirm OK",
        "enabled": True,
        "allow_sensitive": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "screen_process", "parameters": {"text": "ver"}},
        ],
    }
    engine.register_routine(data)
    step = engine.get_routine("confirm_ok_test").steps[0]
    res = await engine._execute_step(engine.get_routine("confirm_ok_test"), step, dry_run=False)
    assert res["status"] == "success"
    assert res["output"] == "tela_ok"


def test_quarantine_on_integrity_divergence(temp_engine_paths):
    """Divergência de hash coloca todas as rotinas em quarentena (D4)."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    data = {
        "id": "quarantine_test",
        "name": "Quarantine Test",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)
    assert engine._quarantine is False

    # Adulteração externa do arquivo JSON sem atualizar o hash
    with open(config_p, "a", encoding="utf-8") as f:
        f.write("\n")

    # Recarrega em nova instância do motor
    engine2 = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")
    engine2.load_routines()

    assert engine2._quarantine is True
    assert "Falha de integridade" in engine2._quarantine_reason
    assert engine2.get_routine("quarantine_test").enabled is False

    # Execução deve ser rejeitada
    with pytest.raises(RoutineQuarantineError, match="bloqueada por quarentena"):
        asyncio.run(engine2.execute_routine("quarantine_test"))


def test_idempotent_ledger_prevents_duplicate_dispatch(temp_engine_paths, fake_clock):
    """Ledger persistido impede novo disparo no mesmo slot de agendamento."""
    config_p, ledger_p = temp_engine_paths
    get_t, set_t, adv_t = fake_clock

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok", clock=get_t)
    data = {
        "id": "sched_routine",
        "name": "Scheduled Routine",
        "enabled": True,
        "trigger": {"type": "schedule", "time": "08:00"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)

    # 08:00:00 -> Elegível
    set_t(datetime(2026, 10, 24, 8, 0, 0))
    dispatched = engine.tick()
    assert dispatched == ["sched_routine"]

    # Chamada repetida no mesmo minuto (08:00:30) -> Bloqueada pelo ledger
    adv_t(30)
    dispatched_again = engine.tick()
    assert dispatched_again == []

    # Simula reinício da aplicação criando nova instância e carregando ledger
    engine_reboot = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok", clock=get_t)
    engine_reboot.load_routines()
    dispatched_after_reboot = engine_reboot.tick()
    assert dispatched_after_reboot == []  # Continua bloqueado para o mesmo slot


def test_boot_trigger_delay_and_session_predicate(temp_engine_paths, fake_clock):
    """Gatilho de boot aguarda atraso de 15s e sessão conectada (D5)."""
    config_p, ledger_p = temp_engine_paths
    get_t, set_t, adv_t = fake_clock
    session_connected = True

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=get_t,
        is_session_connected=lambda: session_connected,
        boot_delay_seconds=15.0,
    )
    data = {
        "id": "boot_routine",
        "name": "Boot Routine",
        "enabled": True,
        "trigger": {"type": "boot"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)

    set_t(datetime(2026, 10, 24, 10, 0, 0))
    engine.notify_boot()

    # Imediatamente após boot (0s) -> Não dispara
    assert engine.tick() == []

    # Após 10s -> Não dispara (abaixo de 15s)
    adv_t(10)
    assert engine.tick() == []

    # Após 16s com sessão desconectada -> Não dispara
    adv_t(6)
    session_connected = False
    assert engine.tick() == []

    # Sessão reconectada -> Dispara
    session_connected = True
    assert engine.tick() == ["boot_routine"]

    # Não repete o disparo de boot no tick seguinte
    adv_t(1)
    assert engine.tick() == []


def test_tick_deferred_on_speech_or_tool_in_flight(temp_engine_paths, fake_clock):
    """Tick adia disparo se houver fala em curso ou ferramenta em voo (D5)."""
    config_p, ledger_p = temp_engine_paths
    get_t, set_t, adv_t = fake_clock
    speech_active = True
    tool_active = False

    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=lambda t, p: "ok",
        clock=get_t,
        is_speech_in_progress=lambda: speech_active,
        is_tool_in_flight=lambda: tool_active,
    )
    data = {
        "id": "sched_deferred",
        "name": "Sched Deferred",
        "enabled": True,
        "trigger": {"type": "schedule", "time": "08:00"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)

    set_t(datetime(2026, 10, 24, 8, 0, 0))

    # Fala ativa -> Adiado
    assert engine.tick() == []

    # Fala termina, mas ferramenta entra em voo -> Adiado
    speech_active = False
    tool_active = True
    assert engine.tick() == []

    # Ambos livres -> Disparado
    tool_active = False
    assert engine.tick() == ["sched_deferred"]


def test_atomic_write_failure_preserves_original(temp_engine_paths, monkeypatch):
    """Falha simulada na substituição atômica preserva o arquivo anterior intacto."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    # 1. Salva estado inicial válido
    data1 = {
        "id": "original_routine",
        "name": "Original",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data1)
    original_content = config_p.read_text(encoding="utf-8")

    # 2. Simula falha durante os.replace
    def failing_replace(src, dst):
        raise OSError("Simulated disk error during replace")

    monkeypatch.setattr(os, "replace", failing_replace)

    # 3. Tenta salvar nova rotina
    data2 = {
        "id": "new_routine",
        "name": "New",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "system_status", "parameters": {}}],
    }
    with pytest.raises(OSError, match="Simulated disk error"):
        engine.register_routine(data2)

    # 4. Verifica que o arquivo original no disco permaneceu inalterado
    assert config_p.read_text(encoding="utf-8") == original_content


# ── Testes de Conformidade Residual (Etapa 4.1.1) ────────────────────────────

def test_step_on_error_inheritance_and_default():
    """Valida herança de on_error da rotina pelo passo e validação sintática."""
    # 1. Padrão abort se nenhum for especificado
    data_default = {
        "id": "step_error_default",
        "name": "Default Abort",
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    r = RoutineDefinition.from_dict(data_default)
    assert r.on_error == "abort"
    assert r.steps[0].on_error is None

    # 2. Herança explícita quando a rotina é 'continue' e passo é None
    data_inherited = {
        "id": "step_error_inherit",
        "name": "Inherit Continue",
        "on_error": "continue",
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    r2 = RoutineDefinition.from_dict(data_inherited)
    assert r2.on_error == "continue"
    assert r2.steps[0].on_error is None

    # 3. on_error inválido no passo levanta RoutineValidationError
    data_invalid = {
        "step_id": "s_bad",
        "tool": "get_current_time",
        "parameters": {},
        "on_error": "ignore_silently",
    }
    with pytest.raises(RoutineValidationError, match="com política 'on_error' inválida"):
        RoutineStep.from_dict(data_invalid)


def test_step_on_error_continue_and_read_only_policy():
    """Passo individual com 'continue' só é aceito para ferramentas estritamente de leitura (D3)."""
    # 1. Sucesso: rotina 'abort', mas passo individual com 'continue' em ferramenta de leitura
    data_ok = {
        "id": "step_continue_ok",
        "name": "Step Continue OK",
        "on_error": "abort",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}, "on_error": "continue"},
            {"step_id": "s2", "tool": "open_app", "parameters": {"app_name": "notepad"}, "on_error": "abort"},
        ],
    }
    r = RoutineDefinition.from_dict(data_ok)
    assert r.steps[0].on_error == "continue"
    assert r.steps[1].on_error == "abort"

    # 2. Recusa: passo individual com 'continue' em ferramenta não de leitura
    data_bad = {
        "id": "step_continue_bad",
        "name": "Step Continue Bad",
        "on_error": "abort",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "window_manager", "parameters": {"action": "tile"}, "on_error": "continue"},
        ],
    }
    with pytest.raises(RoutineValidationError, match="não é Somente Leitura"):
        RoutineDefinition.from_dict(data_bad)

    # 3. Regra 11: screen_process está em READ_ONLY_TOOLS do código, mas fora do teto do prompt
    data_screen_continue = {
        "id": "screen_continue_test",
        "name": "Screen Continue",
        "allow_sensitive": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "screen_process", "parameters": {"text": "ver"}, "on_error": "continue"},
        ],
    }
    with pytest.raises(RoutineValidationError, match="não é Somente Leitura"):
        RoutineDefinition.from_dict(data_screen_continue)


@pytest.mark.asyncio
async def test_step_continue_then_abort_execution(temp_engine_paths):
    """Execução: passo com continue com falha avança; próximo passo com abort com falha interrompe."""
    config_p, ledger_p = temp_engine_paths
    call_log = []

    def mock_failing_dispatcher(tool, params):
        call_log.append(tool)
        raise RuntimeError(f"Simulated error in {tool}")

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=mock_failing_dispatcher)

    data = {
        "id": "continue_then_abort",
        "name": "Continue Then Abort",
        "enabled": True,
        "on_error": "abort",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}, "on_error": "continue"},
            {"step_id": "s2", "tool": "system_status", "parameters": {}, "on_error": "abort"},
            {"step_id": "s3", "tool": "recall_memory", "parameters": {"query": "test"}},
        ],
    }
    engine.register_routine(data)

    report = await engine.execute_routine("continue_then_abort")
    assert report["status"] == "failed"
    assert len(report["steps"]) == 2  # s1 falhou mas continuou; s2 falhou e abortou; s3 não executou
    assert report["steps"][0]["status"] == "failed"
    assert report["steps"][1]["status"] == "failed"
    assert call_log == ["get_current_time", "system_status"]


def test_quarantine_requires_explicit_user_approval(temp_engine_paths):
    """Desativação de quarentena exige aprovação explícita (D4)."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")
    engine._apply_quarantine("Teste de quarentena")
    assert engine._quarantine is True

    # 1. Sem aprovação: rejeitado com RoutineSecurityError
    with pytest.raises(RoutineSecurityError, match="exige aprovação explícita"):
        engine.clear_quarantine()

    with pytest.raises(RoutineSecurityError, match="exige aprovação explícita"):
        engine.clear_quarantine(user_approval=False)

    # 2. Com callback que retorna False: rejeitado
    with pytest.raises(RoutineSecurityError, match="exige aprovação explícita"):
        engine.clear_quarantine(user_approval=lambda: False)

    # 3. Com aprovação explícita (True ou callback verdadeiro): aceito
    engine.clear_quarantine(user_approval=lambda: True)
    assert engine._quarantine is False

    # 4. Compatibilidade via lift_quarantine_with_approval (usando callable ou allow_bool_for_testing)
    engine._apply_quarantine("Teste 2")
    engine.lift_quarantine_with_approval(user_approval=lambda: True)
    assert engine._quarantine is False


def test_enable_routine_requires_explicit_user_approval(temp_engine_paths):
    """Ativação de rotina exige aprovação explícita do usuário (D4 e D6)."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    data = {
        "id": "disabled_routine",
        "name": "Disabled",
        "enabled": False,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)
    assert engine.get_routine("disabled_routine").enabled is False

    # Sem aprovação: rejeitado
    with pytest.raises(RoutineSecurityError, match="requer aprovação explícita"):
        engine.enable_routine("disabled_routine")

    with pytest.raises(RoutineSecurityError, match="requer aprovação explícita"):
        engine.enable_routine("disabled_routine", user_approval=False)

    # Com aprovação explícita via callable: ativado
    ok = engine.enable_routine("disabled_routine", user_approval=lambda: True)
    assert ok is True
    assert engine.get_routine("disabled_routine").enabled is True


def test_load_routines_quarantines_on_disallowed_tool(temp_engine_paths):
    """Carga de arquivo com ferramenta fora da allowlist coloca o sistema em quarentena (D4 e D7)."""
    config_p, ledger_p = temp_engine_paths
    config_p.parent.mkdir(parents=True, exist_ok=True)

    invalid_payload = {
        "version": "1.0",
        "routines": [
            {
                "id": "bad_tool_routine",
                "name": "Bad Tool Routine",
                "enabled": True,
                "trigger": {"type": "manual"},
                "steps": [{"step_id": "s1", "tool": "unauthorized_tool_xyz", "parameters": {}}],
            }
        ],
    }
    config_p.write_text(json.dumps(invalid_payload), encoding="utf-8")

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")
    engine.load_routines()

    assert engine._quarantine is True
    assert "recusada pela allowlist" in engine._quarantine_reason


def test_automatic_trigger_interval_and_sensitive_tools():
    """Gatilho automático 'interval' recusa terminantemente ferramentas sensíveis (D7)."""
    data = {
        "id": "interval_sensitive",
        "name": "Interval Sensitive",
        "allow_sensitive": True,
        "trigger": {"type": "interval", "seconds": 300},
        "steps": [{"step_id": "s1", "tool": "screen_process", "parameters": {"text": "ver"}}],
    }
    with pytest.raises(RoutineValidationError, match="terminantemente proibida em gatilhos automáticos"):
        RoutineDefinition.from_dict(data)


def test_voice_notification_defaults_false():
    """voice_notification possui padrão False na rotina e no passo."""
    step = RoutineStep.from_dict({"step_id": "s1", "tool": "get_current_time", "parameters": {}})
    assert step.voice_notification is False

    routine = RoutineDefinition.from_dict({
        "id": "voice_notif_test",
        "name": "Voice Notif",
        "trigger": {"type": "manual"},
        "steps": [step.to_dict()],
    })
    assert routine.voice_notification is False


def test_example_routines_json_validity():
    """config/routines.example.json é válido, usa apenas ferramentas da allowlist e rotinas desabilitadas."""
    example_path = Path("config") / "routines.example.json"
    assert example_path.exists()

    data = json.loads(example_path.read_text(encoding="utf-8"))
    assert "routines" in data
    assert len(data["routines"]) >= 2

    for r_data in data["routines"]:
        routine = RoutineDefinition.from_dict(r_data)
        assert routine.enabled is False
        assert routine.voice_notification is False
        for s in routine.steps:
            assert s.voice_notification is False
            assert s.tool in ALLOWLIST_V1


# ── Testes de Endurecimento da Etapa 4.3 Fase B (H1, H2, H4) ─────────────────

def test_public_properties_is_killed_and_is_quarantined(temp_engine_paths):
    """H1: is_killed e is_quarantined são propriedades públicas somente leitura."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    # Estado inicial limpo
    assert engine.is_killed is False
    assert engine.is_quarantined is False

    # Kill switch
    engine.stop_all(reason="teste_emergencia")
    assert engine.is_killed is True

    engine.resume_from_kill_switch()
    assert engine.is_killed is False

    # Quarentena
    engine._apply_quarantine("Teste de quarentena")
    assert engine.is_quarantined is True

    engine.clear_quarantine(user_approval=lambda: True)
    assert engine.is_quarantined is False

    # Somente leitura: não podem receber atribuição direta
    with pytest.raises(AttributeError):
        engine.is_killed = True  # type: ignore

    with pytest.raises(AttributeError):
        engine.is_quarantined = True  # type: ignore


def test_boolean_user_approval_rejected_in_production(temp_engine_paths):
    """H2: Booleano solto é terminantemente recusado em clear_quarantine e enable_routine."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    data = {
        "id": "disabled_test",
        "name": "Disabled Test",
        "enabled": False,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)

    # 1. clear_quarantine com booleano sem allow_bool_for_testing
    engine._apply_quarantine("Bloqueio de teste")
    with pytest.raises(RoutineSecurityError, match="allow_bool_for_testing"):
        engine.clear_quarantine(user_approval=True)

    with pytest.raises(RoutineSecurityError, match="allow_bool_for_testing"):
        engine.clear_quarantine(user_approval=False)

    # Com allow_bool_for_testing=True explícito
    assert engine.clear_quarantine(user_approval=True, allow_bool_for_testing=True) is True
    assert engine.is_quarantined is False

    # 2. enable_routine com booleano sem allow_bool_for_testing
    with pytest.raises(RoutineSecurityError, match="allow_bool_for_testing"):
        engine.enable_routine("disabled_test", user_approval=True)

    with pytest.raises(RoutineSecurityError, match="allow_bool_for_testing"):
        engine.enable_routine("disabled_test", user_approval=False)

    # Com allow_bool_for_testing=True explícito
    assert engine.enable_routine("disabled_test", user_approval=True, allow_bool_for_testing=True) is True
    assert engine.get_routine("disabled_test").enabled is True


def test_approval_callables_and_exceptions(temp_engine_paths):
    """H2: Avaliação estrita de callables (aprovação, rejeição e exceção)."""
    config_p, ledger_p = temp_engine_paths
    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok")

    data = {
        "id": "rot_call",
        "name": "Rot Call",
        "enabled": False,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)

    def failing_callback():
        raise RuntimeError("Falha inesperada no prompt de confirmação")

    # Rejeição por callable que retorna False
    engine._apply_quarantine("Teste")
    with pytest.raises(RoutineSecurityError):
        engine.clear_quarantine(user_approval=lambda: False)

    # Rejeição por callable que levanta exceção
    with pytest.raises(RoutineSecurityError):
        engine.clear_quarantine(user_approval=failing_callback)

    # Sucesso por callable que retorna True
    assert engine.clear_quarantine(user_approval=lambda: True) is True

    # Rejeição por callable com exceção em enable_routine
    with pytest.raises(RoutineSecurityError):
        engine.enable_routine("rot_call", user_approval=failing_callback)

    # Sucesso por callable verdadeiro
    assert engine.enable_routine("rot_call", user_approval=lambda: True) is True


@pytest.mark.asyncio
async def test_async_clear_quarantine_and_enable_routine(temp_engine_paths):
    """H2: Versões assíncronas aclear_quarantine e aenable_routine com confirm_gate."""
    config_p, ledger_p = temp_engine_paths

    gate_calls = []

    def fake_gate(name, desc, details, on_confirm):
        gate_calls.append(name)
        on_confirm()

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=lambda t, p: "ok", confirm_gate=fake_gate)

    data = {
        "id": "rot_async",
        "name": "Rot Async",
        "enabled": False,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    }
    engine.register_routine(data)

    # 1. aclear_quarantine: booleano solto recusado
    engine._apply_quarantine("Quarentena async")
    with pytest.raises(RoutineSecurityError, match="allow_bool_for_testing"):
        await engine.aclear_quarantine(user_approval=True)

    # Resolução via confirm_gate quando user_approval é None
    ok_q = await engine.aclear_quarantine()
    assert ok_q is True
    assert engine.is_quarantined is False
    assert "clear_quarantine" in gate_calls

    # 2. aenable_routine: booleano solto recusado (fora de quarentena)
    with pytest.raises(RoutineSecurityError, match="allow_bool_for_testing"):
        await engine.aenable_routine("rot_async", user_approval=True)

    ok_en = await engine.aenable_routine("rot_async")
    assert ok_en is True
    assert engine.get_routine("rot_async").enabled is True
    assert "enable_routine_rot_async" in gate_calls


def test_contract_allow_bool_for_testing_confined_to_engine():
    """H4 / Gate 5: Varre core/ garantindo que allow_bool_for_testing não é usado fora da definição no engine."""
    core_dir = Path("core")
    assert core_dir.exists() and core_dir.is_dir()

    for py_file in core_dir.glob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        if "allow_bool_for_testing" in text:
            assert py_file.name == "routine_engine.py", (
                f"Uso proibido de allow_bool_for_testing encontrado em módulo de produção não autorizado: {py_file.name}"
            )
            tree = ast.parse(text)
            for node in ast.walk(tree):
                # Na definição de funções/métodos, o valor default deve ser estritamente False
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
                        if arg.arg == "allow_bool_for_testing":
                            assert isinstance(default, ast.Constant) and default.value is False, (
                                f"Default permissivo de allow_bool_for_testing em {node.name}: {getattr(default, 'value', default)}"
                            )
                # Em chamadas de função, não pode passar literal True
                elif isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "allow_bool_for_testing":
                            if isinstance(kw.value, ast.Constant):
                                assert kw.value.value is not True, (
                                    "Chamada com allow_bool_for_testing=True proibida em código de produção do core/"
                                )


# ── Testes de Invariantes e Propagação de Falhas (Etapa 4.5.2-F.2.11 / ACH-01 e ACH-04) ─────

@pytest.mark.asyncio
async def test_ach01_external_cancellation_cleans_engine_invariants_and_allows_subsequent_execution(temp_engine_paths):
    """ACH-01: Cancelamento externo de RoutineEngine.execute_routine propaga CancelledError,
    limpa _active_routine_id e _current_cancel_event, libera o lock e permite nova execução."""
    config_p, ledger_p = temp_engine_paths
    step1_started = asyncio.Event()
    step1_can_proceed = asyncio.Event()

    async def controlled_dispatcher(tool, params):
        step1_started.set()
        await step1_can_proceed.wait()
        return "step1_ok"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=controlled_dispatcher)
    engine.register_routine({
        "id": "rot_cancel_test",
        "name": "Cancel Test Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}},
            {"step_id": "s2", "tool": "system_status", "parameters": {}},
        ],
    })

    # Inicia a execução em uma tarefa separada
    exec_task = asyncio.create_task(engine.execute_routine("rot_cancel_test"))
    await step1_started.wait()

    # Valida estado durante a execução do passo 1
    assert engine._lock.locked() is True
    assert engine._active_routine_id == "rot_cancel_test"
    assert engine._current_cancel_event is not None
    assert isinstance(engine._current_cancel_event, asyncio.Event)

    # Cancela externamente a tarefa de execução
    exec_task.cancel()

    # Confirma que CancelledError é propagado sem ser engolido
    with pytest.raises(asyncio.CancelledError):
        await exec_task

    # Confirma que os invariantes do engine foram integralmente limpos
    assert engine._active_routine_id is None
    assert engine._current_cancel_event is None
    assert engine._lock.locked() is False

    # Confirma que uma execução subsequente adquire o lock e conclui com sucesso
    engine.register_routine({
        "id": "rot_followup",
        "name": "Followup Routine",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "f1", "tool": "system_status", "parameters": {}}],
    })

    async def quick_dispatcher(tool, params):
        return "followup_done"

    engine.tool_dispatcher = quick_dispatcher
    report = await engine.execute_routine("rot_followup")
    assert report["status"] == "completed"
    assert report["steps"][0]["status"] == "success"
    assert engine._active_routine_id is None
    assert engine._current_cancel_event is None
    assert engine._lock.locked() is False


@pytest.mark.asyncio
async def test_ach01_cleanup_does_not_clear_foreign_cancel_event(temp_engine_paths):
    """ACH-01: A cláusula finally de RoutineEngine.execute_routine não apaga estado se o evento
    de cancelamento atual pertencer a outra execução ou tiver sido substituído."""
    config_p, ledger_p = temp_engine_paths

    foreign_event = asyncio.Event()

    async def dispatcher_tamper(tool, params):
        # Simula anomalia externa onde outro evento é injetado no motor durante a execução
        engine._current_cancel_event = foreign_event
        engine._active_routine_id = "other_routine"
        return "tampered_done"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=dispatcher_tamper)
    engine.register_routine({
        "id": "rot_tamper",
        "name": "Tamper Test",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "get_current_time", "parameters": {}}],
    })

    await engine.execute_routine("rot_tamper")
    # Como o evento foi substituído e o active_id divergiu, o finally NÃO limpa o estado alheio
    assert engine._current_cancel_event is foreign_event
    assert engine._active_routine_id == "other_routine"


@pytest.mark.asyncio
async def test_ach04_dispatcher_failed_dict_aborts_routine(temp_engine_paths):
    """ACH-04: Retorno {'status': 'failed', 'error': ...} do despachante é reconhecido como falha
    do passo e aplica a política on_error='abort', não executando passos posteriores."""
    config_p, ledger_p = temp_engine_paths
    dispatched_steps = []

    def mock_dispatcher(tool, params):
        dispatched_steps.append(tool)
        if tool == "get_current_time":
            # Retorno estruturado de falha padrão do RoutineHostManager / action failure
            return {"status": "failed", "tool": tool, "error": "Falha de rede simulada no despachante"}
        return "unexpected_success"

    audit_events = []
    engine = RoutineEngine(
        config_p,
        ledger_p,
        tool_dispatcher=mock_dispatcher,
        audit_logger=lambda ev: audit_events.append(ev),
    )
    engine.register_routine({
        "id": "rot_fail_abort",
        "name": "Fail Abort Test",
        "enabled": True,
        "on_error": "abort",
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}},
            {"step_id": "s2", "tool": "system_status", "parameters": {}},
        ],
    })

    report = await engine.execute_routine("rot_fail_abort")

    # Passo 1 deve ser registrado como failed
    assert report["status"] == "failed"
    assert len(report["steps"]) == 1
    assert report["steps"][0]["step_id"] == "s1"
    assert report["steps"][0]["status"] == "failed"
    assert "Falha de rede simulada" in report["steps"][0]["error"]

    # Passo 2 NÃO pode ter sido executado
    assert dispatched_steps == ["get_current_time"]

    # Eventos de auditoria emitidos pelo motor
    step_error_logs = [e for e in audit_events if "event=STEP_ERROR" in e]
    abort_logs = [e for e in audit_events if "event=ROUTINE_ABORTED" in e]
    assert len(step_error_logs) == 1
    assert len(abort_logs) == 1


@pytest.mark.asyncio
async def test_ach04_dispatcher_failed_dict_with_continue_policy(temp_engine_paths):
    """ACH-04: Retorno {'status': 'failed'} com on_error='continue' avança para o próximo passo."""
    config_p, ledger_p = temp_engine_paths
    dispatched_steps = []

    def mock_dispatcher(tool, params):
        dispatched_steps.append(tool)
        if tool == "get_current_time":
            return {"status": "failed", "tool": tool, "error": "Aviso não fatal"}
        return "step2_success_payload"

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=mock_dispatcher)
    engine.register_routine({
        "id": "rot_fail_continue",
        "name": "Fail Continue Test",
        "enabled": True,
        "on_error": "abort",  # Default da rotina é abort, mas o passo 1 sobrescreve com continue
        "trigger": {"type": "manual"},
        "steps": [
            {"step_id": "s1", "tool": "get_current_time", "parameters": {}, "on_error": "continue"},
            {"step_id": "s2", "tool": "system_status", "parameters": {}},
        ],
    })

    report = await engine.execute_routine("rot_fail_continue")

    # Rotina conclui porque s1 falhou mas continuou, e s2 teve sucesso
    assert report["status"] == "completed"
    assert len(report["steps"]) == 2
    assert report["steps"][0]["status"] == "failed"
    assert "Aviso não fatal" in report["steps"][0]["error"]
    assert report["steps"][1]["status"] == "success"
    assert "step2_success_payload" in report["steps"][1]["output"]
    assert dispatched_steps == ["get_current_time", "system_status"]


@pytest.mark.asyncio
async def test_ach04_business_dict_output_preserved_as_success(temp_engine_paths):
    """ACH-04: Dicionários normais de resultado que não representem falha operacional
    não são classificados incorretamente como erro."""
    config_p, ledger_p = temp_engine_paths

    def mock_dispatcher(tool, params):
        # Dicionário de negócio legítimo
        return {
            "status": "operational",
            "cpu_percent": 12.5,
            "memory_available_mb": 8192,
            "details": "All subsystems healthy, 0 failed processes",
        }

    engine = RoutineEngine(config_p, ledger_p, tool_dispatcher=mock_dispatcher)
    engine.register_routine({
        "id": "rot_business_dict",
        "name": "Business Dict Test",
        "enabled": True,
        "trigger": {"type": "manual"},
        "steps": [{"step_id": "s1", "tool": "system_status", "parameters": {}}],
    })

    report = await engine.execute_routine("rot_business_dict")
    assert report["status"] == "completed"
    assert report["steps"][0]["status"] == "success"
    assert "operational" in report["steps"][0]["output"]
    assert "cpu_percent" in report["steps"][0]["output"]

